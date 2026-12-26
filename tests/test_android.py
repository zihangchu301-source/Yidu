"""Exercise the actual Android Python bootstrap without touching the desktop profile."""
from pathlib import Path
import subprocess
import sys
import unittest


class AndroidStartupTest(unittest.TestCase):
    def test_concurrent_start_and_activity_recreation(self):
        subprocess.run([sys.executable, "-X", "utf8", "-c", r"""
import concurrent.futures
import pathlib
import shutil
import sys
import tempfile
import urllib.request

sys.path[:0] = ["python_shims", "source"]
import yidu_android as bridge

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    home = pathlib.Path(tmp)
    (home / "static").mkdir()
    for name in ("app.js", "mobile.js", "style.css", "mobile.css", "brand.png"):
        shutil.copyfile("static/" + name, home / "static" / name)
    shutil.copytree("source/templates", home / "templates")
    with concurrent.futures.ThreadPoolExecutor(8) as workers:
        ports = set(workers.map(bridge.start, [tmp] * 16))
    assert len(ports) == 1
    port = ports.pop()
    assert bridge.start(tmp) == port
    _, server, worker = bridge._service
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open(f"http://127.0.0.1:{port}/?android=1", timeout=5) as res:
            html = res.read().decode()
        assert 'class="is-android"' in html and "mobile.js" in html
        assert 'id="llm-backend"' not in html
        with op.open(f"http://127.0.0.1:{port}/api/books", timeout=5) as res:
            assert res.status == 200
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
        assert not worker.is_alive()
"""], cwd=Path(__file__).resolve().parents[1], check=True, timeout=40)
