"""Exercise the shelf with Chromium touch input. Pass an APK to check its bundled UI."""
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from zipfile import ZipFile

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]


def swipe(page, session, x, start, end):
    def send(kind, y):
        points = [] if kind == "touchEnd" else [{"x": x, "y": int(y), "id": 1}]
        session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    send("touchStart", start)
    for step in range(1, 11):
        send("touchMove", start + (end - start) * step / 10)
        page.wait_for_timeout(20)
    page.wait_for_timeout(100)
    send("touchEnd", 0)
    page.wait_for_timeout(250)


def check(browser, port, width, height):
    page = browser.new_page(viewport={"width": width, "height": height},
                            is_mobile=True, has_touch=True, reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    session = page.context.new_cdp_session(page)
    page.goto(f"http://127.0.0.1:{port}/?android=1")
    page.wait_for_selector(".is-android .book-card")
    page.wait_for_function("document.scrollingElement.scrollHeight > innerHeight + 250")
    page.wait_for_timeout(250)
    dock = page.locator("#btn-import")
    initial = dock.bounding_box()["y"]
    for x in (int(width * .25), width // 2):
        swipe(page, session, x, height * .68, height * .26)
        y = page.evaluate("scrollY")
        assert y > 40, (width, "shelf did not move", y)
        assert abs(dock.bounding_box()["y"] - initial) < 1
        assert not page.is_visible(".modal:not([hidden])")
        assert not page.is_visible("#reader-view")
        swipe(page, session, x, height * .26, height * .68)
        back = page.evaluate("scrollY")
        assert back < y - 40, (width, "cannot scroll back", y, back)
        print(f"{width}x{height}, x={x}, scrollY {y} -> {back}")
    if width == 390:
        # A touch release over the new backdrop used to dismiss the dialog.
        box = page.locator(".cover-wrap").first.bounding_box()
        session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [
            {"x": box["x"] + 50, "y": box["y"] + 60, "id": 1}]})
        page.wait_for_timeout(750)
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_timeout(250)
        assert page.is_visible("#confirm-modal"), "release dismissed deletion prompt"
        page.locator("#confirm-cancel").tap()
        assert page.locator(".book-card").count() == 16
        print("long press and cancel OK")
    assert not errors, errors
    page.close()


def run(home, apk):
    sys.path[:0] = [str(ROOT / "python_shims"), str(ROOT / "source")]
    os.environ["YIDU_HOME"] = str(home)
    from config import load_config
    from server import create_app

    for rel in ("static/app.js", "static/mobile.js", "static/style.css", "static/mobile.css",
                "static/brand.png", "templates/index.html"):
        path = home / rel
        path.parent.mkdir(exist_ok=True)
        if apk:
            with ZipFile(apk) as archive:
                path.write_bytes(archive.read("assets/" + rel))
        else:
            shutil.copyfile((ROOT / "source" if rel.startswith("templates") else ROOT) / rel, path)
    (home / "config.ini").write_text(
        "[api]\napi_key=test\nmodel=test\nbase_url=https://reader.invalid/v1\n"
        "[cloud]\nsync_enabled=false\n", encoding="utf8")
    app = create_app(load_config(), template_folder=str(home / "templates"))
    store = app.config["STORE"]
    for i in range(16):
        store.add_book(f"{i:032x}", f"Sample {i}", "Demo", None, 2, 100, "en")
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                for width, height in ((390, 844), (360, 640), (812, 375)):
                    check(browser, server.server_port, width, height)
                browser.close()
        finally:
            server.shutdown()
            worker.join()
            store.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder), sys.argv[1] if len(sys.argv) > 1 else None)
