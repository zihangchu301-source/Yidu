# -*- coding: utf-8 -*-
"""
server.py —— 服务层（Flask 路由）
==================================
职责：做“网页界面”和“后台逻辑”之间的桥梁。网页里的每一次点击，
      最终都是调用这里的一个接口（API）。

接口一览（前端 app.js 里会用到）：
    书库
      GET    /api/books                       列出书库
      POST   /api/books/import                导入一本 EPUB（上传文件）
      DELETE /api/books/<hash>                删除一本书
      POST   /api/books/<hash>/readtime       阅读时长心跳上报（前端每 30 秒一次）
    阅读
      GET    /api/books/<hash>/chapters       章节列表（目录）
      GET    /api/books/<hash>/chapter/<n>    获取第 n 章正文 + 中文缓存 + 划线
      POST   /api/books/<hash>/locate         按词在原文里找位置（老查词记录跳回原文用）
    朗读
      POST   /api/tts                         英语朗读：把一句英文合成 WAV 音频
    翻译
      POST   /api/translate                   点词/句即时翻译
      POST   /api/translate-image             图片翻译（图表英文→中文小字，带坐标，带缓存）
      POST   /api/dictionary                  查词典（单词/短语的英汉释义，带缓存）
      GET    /api/dictionary/history          查词记录（词典面板里按书分组显示"查过哪些词"）
      DELETE /api/dictionary/history          清空查词记录
      DELETE /api/dictionary/history/word     删除单个词的查词记录（?word=）
      POST   /api/books/<hash>/chapter/<n>/translate  按需翻译某一章（「对照」模式自动补齐用）
      POST   /api/books/<hash>/translate      启动全文翻译（后台线程）
      GET    /api/books/<hash>/translate/progress   查询进度
      POST   /api/books/<hash>/translate/cancel     取消翻译
    标注
      GET    /api/books/<hash>/annotations    列出书签/笔记/划线
      POST   /api/books/<hash>/annotations    新增一条
      DELETE /api/annotations/<id>            删除一条
    设置
      GET    /api/settings                    读取当前大模型配置（供设置面板回填）
      POST   /api/settings                    保存大模型配置（写回 config.ini 并立即生效）
      POST   /api/settings/test               用当前配置测试连接
      POST   /api/theme                       保存浅色 / 深色主题（写回 config.ini，重启后仍生效）

设计要点（方便其它 AI / 人修改）：
    * create_app(cfg) 是唯一入口，所有依赖（store/translator）挂在 app.config 上。
    * 全文翻译跑在后台线程，接口立刻返回；前端靠轮询进度接口显示进度条。
    * 每个写操作的错误都用中文返回，前端直接弹出即可。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading

from flask import Flask, Response, jsonify, make_response, render_template, request

from config import (
    DEFAULT_CONFIG_PATH,
    IDLE_MINUTES,
    save_api_settings,
    save_cloud_settings,
    ConfigError,
    load_config,
    save_theme,
)
from chapters import get_chapter_html
from state_manager import (
    Store,
    compute_book_hash,
    detect_language,
    ANNO_BOOKMARK,
    ANNO_HIGHLIGHT,
    ANNO_NOTE,
)
from translator import FatalAPIError, Translator, test_connection
from tts_engine import synthesize_english
from cloud import AuthError, CloudError, NetworkError, SyncEngine

_CONFIG_LOCK = threading.Lock()


# ======================================================================
# 应用工厂
# ======================================================================
def _asset_version(app: Flask) -> str:
    """
    生成前端静态资源的“版本号”，用于给 style.css / app.js 加 ?v=。
    取这两个文件的修改时间：文件一改，URL 就变，浏览器必然重新加载，
    从而根治“改了前端却因为缓存看到旧界面、必须手动强刷”的老毛病。
    """
    stamp = 0
    for name in ("style.css", "app.js", "mobile.css", "mobile.js"):
        try:
            stamp = max(stamp, int(os.path.getmtime(os.path.join(app.static_folder, name))))
        except OSError:
            pass
    return str(stamp)


def _gguf_label(filename: str) -> str:
    """Hy-MT2-1.8B-Q8_0.gguf → "Hy-MT2-1.8B · Q8_0"，给设置面板显示用。"""
    stem = filename[:-5] if filename.lower().endswith(".gguf") else filename
    m = re.match(r"^(.*?)[-_](q\d+[a-z0-9_]*|f16|fp16|bf16|1\.25bit|2bit)$", stem, re.I)
    if m:
        return f"{m.group(1)} · {m.group(2)}"
    return stem


def create_app(cfg, static_folder: str | None = None,
               template_folder: str | None = None) -> Flask:
    """创建并配置 Flask 应用。

    static_folder / template_folder 只在“代码与数据不在同一目录”的场景需要，
    比如安卓版（代码打包在只读资源里，static 要指向应用可写目录）。
    桌面版不传时，static 自动指到运行目录下的 static（和书库 books/ 同一个地方），
    这样源码运行和 exe 运行看到的是同一套 css/js。
    """
    if not static_folder:
        # books_dir = <运行目录>/static/books，往上取一层就是 static
        static_folder = os.path.dirname(cfg.books_dir)
    app = Flask(__name__,
                static_folder=static_folder,
                template_folder=template_folder or "templates")
    # 任务、去重和排队都属于当前书库，测试与多实例之间不能共享。
    jobs = {}
    jobs_lock = threading.Condition()
    chapter_lock = threading.Lock()
    chapter_jobs = {}
    library_lock = threading.Lock()
    config_path = cfg.config_path or DEFAULT_CONFIG_PATH
    app.config["CFG"] = cfg

    @app.before_request
    def validate_request():
        key = (request.view_args or {}).get("book_hash")
        if key is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            return jsonify(error="无效的书籍标识。"), 400
        if any(type(v) is int and not 0 <= v < 2**63 for v in (request.view_args or {}).values()):
            return jsonify(error="位置超出范围。"), 400
        if request.is_json and request.get_data():
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return jsonify(error="请提供 JSON 对象。"), 400
            for field in ("chapter_index", "seg_index"):
                if body.get(field) is not None:
                    try:
                        valid = 0 <= int(body[field]) < 2**63
                    except (TypeError, ValueError, OverflowError):
                        valid = False
                    if not valid:
                        return jsonify(error="阅读位置超出范围。"), 400
            if request.endpoint != "save_prefs" and any(
                value is not None and not isinstance(value, str) for key, value in body.items()
                if key in ("text", "context", "word", "src", "theme", "api_key", "base_url", "model",
                           "lookup_engine", "lookup_api_key", "lookup_base_url", "lookup_model",
                           "email", "password", "url", "key", "note", "book_hash", "target")
            ):
                return jsonify(error="请检查文本字段格式。"), 400

    store = Store(cfg.db_path)
    app.config["STORE"] = store
    # 老书没有语种记录：启动时补测一次（中文书阅读器不显示翻译功能）
    store.backfill_languages()
    app.config["TRANSLATOR"] = Translator(cfg, store)
    # 云端账号 / 同步（没配 [cloud] 时所有接口都会给一句"还没配置"的提示，不影响本地功能）
    app.config["CLOUD"] = SyncEngine(
        store,
        os.path.join(cfg.state_dir, "cloud.json"),
        getattr(cfg, "supabase_url", "") or "",
        getattr(cfg, "supabase_anon_key", "") or "",
    )
    # 让返回的中文不被转义成 \uXXXX（Flask 3 的写法）
    app.json.ensure_ascii = False

    # ------------------------------------------------------------------
    # 页面
    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        resp = make_response(render_template("index.html",
                                             default_font_size=cfg.default_font_size,
                                             default_theme=cfg.default_theme,
                                             idle_options=IDLE_MINUTES,
                                             palette=store.get_app_kv("palette", "blue"),
                                             android=request.args.get("android") == "1",
                                             asset_version=_asset_version(app)))
        # 页面骨架（HTML）不缓存：改了 index.html 并重启服务后，
        # 浏览器一定能拿到新页面，不会出现“新 JS 配旧 HTML”导致的空白/报错。
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return resp

    # ------------------------------------------------------------------
    # 书库
    # ------------------------------------------------------------------
    @app.get("/api/books")
    def list_books():
        books = store.list_books()
        anno_counts = store.counts_by_book()  # 一次查询把所有书的标注数量捞出来
        counts = store.translation_counts()
        for b in books:
            b["progress"] = counts.get(b["book_hash"], {"total": 0, "done": 0, "failed": 0})
            b["cover_url"] = (
                f"/static/books/{b['book_hash']}/{b['cover']}" if b.get("cover") else None
            )
            # 标注数量：书签 / 笔记功能已删除，现在只统计划线
            b["counts"] = {
                "highlight": anno_counts.get(b["book_hash"], {}).get(ANNO_HIGHLIGHT, 0),
            }
        return jsonify(books)

    @app.post("/api/books/import")
    def import_book():
        """接收上传的 EPUB，解析并落盘到书库目录。"""
        file = request.files.get("file")
        if file is None or not file.filename:
            return jsonify({"error": "没有收到文件。"}), 400
        if not file.filename.lower().endswith(".epub"):
            return jsonify({"error": "只支持 .epub 格式的电子书。"}), 400

        # 先存到临时文件，算 hash 并解析
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".epub")
        os.close(tmp_fd)
        try:
            file.save(tmp_path)
            book_hash = compute_book_hash(tmp_path)
            book_dir = os.path.join(cfg.books_dir, book_hash)

            with library_lock:
                return register_book(book_hash, tmp_path, book_dir)
        except Exception as exc:
            return jsonify({"error": f"导入失败：{exc}"}), 500
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def register_book(book_hash, tmp_path, book_dir):
        # 已经导入过、而且正文文件确实在本机：直接返回（保证幂等）
        existing = store.get_book(book_hash)
        has_content = os.path.isfile(os.path.join(book_dir, "titles.json"))
        if (existing and has_content and
                all(os.path.isfile(os.path.join(book_dir, f"ch_{i}.html"))
                    for i in range(existing["chapter_count"] or 0)) and
                store.stats(book_hash)["total"] == existing["seg_count"]):
            return jsonify({"book_hash": book_hash, "title": existing["title"],
                            "already_exists": True})

        # 走到这里有两种情况：
        #   1) 全新导入
        #   2) 书目记录是云端同步过来的（另一台设备导过），但 epub 正文没跟过来 ——
        #      这时必须把文件补齐，否则「说导过了又打不开」。
        #      注意：不覆盖旧的笔记 / 进度 / 阅读时长。
        from epub_processor import parse_epub
        try:
            data = parse_epub(tmp_path, book_hash)
        except Exception as exc:
            return jsonify(error=f"无法解析 EPUB：{exc}"), 400

        # ---- 落盘：章节、目录标题、图片、封面 ----
        os.makedirs(os.path.join(book_dir, "assets"), exist_ok=True)
        titles = {}
        for ch in data["chapters"]:
            with open(os.path.join(book_dir, f"ch_{ch['index']}.html"), "w",
                      encoding="utf-8") as f:
                f.write(ch["html"])
            titles[str(ch["index"])] = ch["title"]
        for img in data["images"]:
            try:
                with open(os.path.join(book_dir, "assets", img["name"]), "wb") as f:
                    f.write(img["data"])
            except Exception:
                continue
        cover_name = None
        if data["cover"]:
            cover_name = data["cover"]["name"]
            try:
                with open(os.path.join(book_dir, cover_name), "wb") as f:
                    f.write(data["cover"]["data"])
            except Exception:
                cover_name = None

        # ---- 登记数据库 ----
        # 语种：抽前 60 段正文判断中英文（中文书阅读器里不显示翻译入口）
        language = detect_language([s["text"] for s in data["segments"][:60]])
        store.register_import(book_hash, data, cover_name, language)
        # 最后才写完成标记，失败可安全重试。
        handle, temporary = tempfile.mkstemp(dir=book_dir)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump(titles, f, ensure_ascii=False)
            os.replace(temporary, os.path.join(book_dir, "titles.json"))
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

        return jsonify({"book_hash": book_hash, "title": data["title"],
                        "chapters": len(data["chapters"]),
                        "segments": len(data["segments"]),
                        "repaired": bool(existing)})

    @app.delete("/api/books/<book_hash>")
    def delete_book(book_hash):
        # 先停掉这本书可能正在跑的全文翻译：否则删完书它还在后台继续请求 API，
        # 既白花钱，又可能把翻译结果写回一个已经不存在的书。
        with library_lock, jobs_lock:
            if not store.get_book(book_hash):
                return jsonify(error="书不存在。"), 404
            job = jobs.pop(book_hash, None)
            if job:
                job["cancel"].set()
            if book_hash in chapter_jobs:
                chapter_jobs[book_hash].set()
            store.delete_book(book_hash)
            book_dir = os.path.join(cfg.books_dir, book_hash)
            if os.path.isdir(book_dir):
                shutil.rmtree(book_dir, ignore_errors=True)
        return jsonify({"ok": True})

    @app.post("/api/books/<book_hash>/readtime")
    def report_readtime(book_hash):
        """前端阅读页每 30 秒上报一次本段阅读秒数，存进这本书的累计时长。"""
        if not store.get_book(book_hash):
            return jsonify({"error": "书不存在。"}), 404
        data = request.get_json(silent=True) or {}
        try:
            seconds = int(data.get("seconds", 0))
        except (TypeError, ValueError, OverflowError):
            seconds = 0
        if seconds <= 0:
            return jsonify(error="阅读时长必须为正数。"), 400
        # 只信 1~300 秒之间的数：防止页码出错乱传大数把时长撑爆
        seconds = max(1, min(seconds, 300))
        store.add_read_seconds(book_hash, seconds)
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # 朗读（英语书；中文书前端不显示入口）
    # ------------------------------------------------------------------
    @app.post("/api/tts")
    def tts_audio():
        """
        把一句英文合成为 WAV 音频。

        为什么放在后台：桌面版窗口（WebView2）里只能拿到中文朗读声音，
        浏览器自带的朗读念不了英文；后台用 Windows 的英文声音（如 Zira）
        合成好再交给前端用 <audio> 播放，声音才地道、也才能自由暂停 / 调语速。
        """
        data = request.get_json(silent=True) or {}
        text = (data.get("text") or "").strip()
        if not text:
            return jsonify({"error": "没有要朗读的文字。"}), 400
        if len(text) > 500:
            return jsonify({"error": "这一句太长了，朗读已跳过。"}), 400
        try:
            wav = synthesize_english(text, data.get("rate", 1))
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        return Response(
            wav,
            mimetype="audio/wav",
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------------
    # 阅读
    # ------------------------------------------------------------------
    @app.get("/api/books/<book_hash>/chapters")
    def chapters(book_hash):
        """返回目录：[{index, title}, ...]。标题来自导入时保存的 titles.json。"""
        book = store.get_book(book_hash)
        if not book:
            return jsonify({"error": "书不存在。"}), 404
        return jsonify(chapter_titles(book_hash, book))

    def chapter_titles(book_hash, book):
        book_dir = os.path.join(cfg.books_dir, book_hash)
        titles = {}
        titles_path = os.path.join(book_dir, "titles.json")
        if os.path.isfile(titles_path):
            with open(titles_path, "r", encoding="utf-8") as f:
                try:
                    parsed = json.load(f)
                    if isinstance(parsed, dict):
                        titles = parsed
                except ValueError:
                    pass
        result = []
        for i in range(book["chapter_count"]):
            result.append({
                "index": i,
                "title": titles.get(str(i)) or f"第 {i + 1} 章",
            })
        return result

    @app.get("/api/books/<book_hash>/chapter/<int:chapter_index>")
    def chapter(book_hash, chapter_index):
        book = store.get_book(book_hash)
        if not book:
            return jsonify({"error": "书不存在。"}), 404
        book_dir = os.path.join(cfg.books_dir, book_hash)
        html = get_chapter_html(book_dir, chapter_index)
        if html is None:
            # 区别两种情况：书是真的没这一章，还是这本书的正文根本没下载到本机
            # （书目记录是从云端同步过来的，epub 文件没跟过来 —— 见导入接口的说明）
            if not os.path.isdir(book_dir):
                return jsonify({
                    "error": "这本书的正文还没下载到本机。请重新导入一次同一个 epub 文件，"
                             "笔记和阅读进度会保留。",
                    "need_file": True,
                }), 409
            return jsonify({"error": "章节不存在。"}), 404
        payload = {
            "index": chapter_index,
            "total_chapters": book["chapter_count"],
            "html": html,
            "translations": store.get_chapter_translations(book_hash, chapter_index),
            "highlights": store.get_highlights(book_hash, chapter_index),
        }
        if request.args.get("toc") == "1":
            payload["chapters"] = chapter_titles(book_hash, book)
        return jsonify(payload)

    @app.post("/api/books/<book_hash>/locate")
    def locate_word(book_hash):
        """
        在书的原文里按词找位置，返回第一处 {chapter_index, seg_index, text}。

        用途：老版本的查词记录只记了单词、没记「在哪一章哪一段查的」，
        用户点词条想跳回原文时，用这个接口按词现搜一次（搜过的结果会缓存）。
        新记录在查词时就把章节 / 段落存进 dict_history 了，不会走这里。
        """
        book = store.get_book(book_hash)
        if not book:
            return jsonify({"error": "书不存在。"}), 404
        body = request.get_json(silent=True) or {}
        word = " ".join((body.get("word") or "").split()).strip()
        if not word:
            return jsonify({"error": "没有指定要查找的词。"}), 400

        if len(word) > 2000:
            return jsonify(error="查找内容过长。"), 400
        book_dir = os.path.join(cfg.books_dir, book_hash)
        needle = word.lower()
        result = store.locate(book_hash, needle)
        if result and os.path.isfile(os.path.join(book_dir, f"ch_{result['chapter_index']}.html")):
            return jsonify(result)
        # 兼容只有 HTML 或段落表不完整的老书。完整书未命中时无需重复解析。
        if result or not book.get("seg_count") or store.stats(book_hash)["total"] != book["seg_count"]:
            from bs4 import BeautifulSoup
            for ci in range(book["chapter_count"]):
                html = get_chapter_html(book_dir, ci)
                if not html:
                    continue
                for span in BeautifulSoup(html, "html.parser").select("span.seg[data-i]"):
                    text = " ".join(span.get_text(" ", strip=True).split())
                    if needle in text.lower():
                        return jsonify(chapter_index=ci, seg_index=int(span["data-i"]), text=text[:300])
        return jsonify({"error": "没有在原文里找到这个词所在的句子。"}), 404

    # ------------------------------------------------------------------
    # 翻译
    # ------------------------------------------------------------------
    @app.post("/api/translate")
    def translate_selection():
        """点词/句即时翻译。"""
        body = request.get_json(silent=True) or {}
        text = (body.get("text") or "").strip()
        context = (body.get("context") or "").strip()
        if not text:
            return jsonify({"error": "没有选中文字。"}), 400
        if len(text) > 2000:
            return jsonify({"error": "选中的内容太长，请分段翻译。"}), 400
        try:
            result = app.config["TRANSLATOR"].translate_phrase(text, context=context)
            return jsonify({"text": text, "translation": result})
        except FatalAPIError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"翻译失败：{exc}"}), 500

    @app.post("/api/translate-image")
    def translate_image():
        """
        图片翻译：传入 {"src": "/static/books/<hash>/assets/<文件名>"}，
        返回 {"items": [{"en","zh","x","y","w","h"}...], "cached": bool}，
        坐标为图片宽/高的百分比。结果按图片内容 hash 缓存，空结果也缓存。
        只允许书库 assets 目录下的图片，防目录穿越。
        """
        body = request.get_json(silent=True) or {}
        src = (body.get("src") or "").strip()
        m = re.fullmatch(
            r"/static/books/([0-9a-fA-F]+)/assets/([^/\\]+)", src)
        if not m:
            return jsonify({"error": "图片路径不合法。"}), 400
        book_hash, filename = m.group(1), m.group(2)
        ext = os.path.splitext(filename)[1].lower()
        mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".png": "image/png", ".gif": "image/gif",
                ".webp": "image/webp"}.get(ext)
        if not mime:
            return jsonify({"error": "不支持的图片格式。"}), 400
        assets_dir = os.path.realpath(
            os.path.join(cfg.books_dir, book_hash, "assets"))
        path = os.path.realpath(os.path.join(assets_dir, filename))
        if os.path.commonpath([assets_dir, path]) != assets_dir:
            return jsonify({"error": "图片路径不合法。"}), 400
        if not os.path.isfile(path):
            return jsonify({"error": "图片不存在。"}), 404
        if os.path.getsize(path) > 10 * 1024 * 1024:
            return jsonify({"error": "图片太大，跳过翻译。"}), 400
        with open(path, "rb") as fh:
            data = fh.read()
        # 缓存键带版本号：2026-12-21 晚把提示词从「逐行」改成「按文字块」，
        # 旧缓存是拆散的行级碎片（如 "包括实物" + "社会转移"）且坐标不准，不能再喂给新版排版。
        # 例外的「空结果」（纯照片、确实没有文字）与提示词无关，旧缓存继续沿用，省一次调用。
        image_sha = hashlib.sha256(data).hexdigest()
        image_key = "v2:" + image_sha
        cached = store.get_image_translation(image_key)
        if cached is None:
            legacy = store.get_image_translation(image_sha)
            if legacy == []:
                cached = legacy
        if cached is not None:
            return jsonify({"items": cached, "cached": True})
        try:
            items = app.config["TRANSLATOR"].translate_image(data, mime)
        except FatalAPIError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"图片翻译失败：{exc}"}), 500
        store.set_image_translation(image_key, items)
        return jsonify({"items": items, "cached": False})

    @app.post("/api/dictionary")
    def dictionary():
        """
        查词典：传入 text（单词或短语），返回结构化词条（音标 / 词性 / 中文释义 / 例句）。
        结果有本地缓存，同一个词查第二次不再调用模型。

        查成功后会记进 dict_history —— 阅读器气泡里的「词典」也走这个接口，
        所以两个入口查过的词都会出现在词典面板的「查词记录」里。

        传 body 里的 record=false 表示"别记进查词记录"：笔记页一次性给几十条划线
        批量查词义时用，免得把「查词记录」刷满用户没主动查过的词（词条本身照样缓存）。
        传 book_hash 表示"这次是在哪本书里查的"，词典面板按书分格显示（见第 15 轮）。
        """
        body = request.get_json(silent=True) or {}
        text = (body.get("text") or "").strip()
        if not text:
            return jsonify({"error": "没有选中内容。"}), 400
        if len(text) > 60:
            return jsonify({"error": "词典适合查单词或短语，请选择短一点的内容。"}), 400
        try:
            entry = app.config["TRANSLATOR"].lookup_word(text)
        except FatalAPIError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"查询失败：{exc}"}), 500
        if body.get("record", True):
            # 查成功才记，查失败不留记录
            try:
                chapter_index = int(body.get("chapter_index"))
            except (TypeError, ValueError):
                chapter_index = None
            try:
                seg_index = int(body.get("seg_index"))
            except (TypeError, ValueError):
                seg_index = None
            store.add_dict_history(
                text,
                book_hash=(body.get("book_hash") or "").strip(),
                chapter_index=chapter_index,
                seg_index=seg_index,
            )
        return jsonify(entry)

    @app.get("/api/dictionary/history")
    def dict_history():
        """返回查词记录（最近查的排前面），供词典面板显示。"""
        return jsonify(store.list_dict_history(engine=app.config["TRANSLATOR"].lookup_cache_tag))

    @app.delete("/api/dictionary/history")
    def clear_dict_history():
        """清空查词记录。"""
        store.clear_dict_history()
        return jsonify({"ok": True})

    @app.delete("/api/dictionary/history/word")
    def delete_dict_word():
        """删除单个词的查词记录（查词记录页每个词后面的「删除」）。"""
        word = (request.args.get("word") or "").strip()
        if not word:
            return jsonify({"error": "没有指定要删除的词。"}), 400
        deleted = store.delete_dict_history(word)
        return jsonify({"ok": True, "deleted": deleted})

    @app.post("/api/books/<book_hash>/chapter/<int:chapter_index>/translate")
    def translate_chapter(book_hash, chapter_index):
        """
        按需翻译某一章里尚未翻译的段落（阅读器「对照」模式自动补齐译文用）。

        设计取舍：
          * 若整本书的“全文翻译”任务正在跑，本接口不重复翻译，直接返回该章现有结果
            （后台任务会陆续把这一章翻好），避免重复扣费。
          * 用 chapter_lock 串行化“按章翻译”，防止快速滚动时并发触发多章同时翻译。
          * 翻译完返回该章最新的译文与划线，前端直接覆盖本地缓存并重绘即可。
        """
        try:
            with chapter_lock:
                with jobs_lock:
                    book = store.get_book(book_hash)
                    if not book or chapter_index >= book["chapter_count"]:
                        return jsonify(error="章节不存在。"), 404
                    if jobs.get(book_hash, {}).get("progress", {}).get("status") == "running":
                        return jsonify(
                            translations=store.get_chapter_translations(book_hash, chapter_index),
                            highlights=store.get_highlights(book_hash, chapter_index),
                            result=dict(total=0, done=0, failed=0, cancelled=False), busy=True)
                    chapter_jobs[book_hash] = cancel = threading.Event()
                try:
                    result = app.config["TRANSLATOR"].translate_chapter(book_hash, chapter_index, cancel)
                finally:
                    with jobs_lock:
                        chapter_jobs.pop(book_hash, None)
                        jobs_lock.notify_all()
        except FatalAPIError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"翻译失败：{exc}"}), 500

        return jsonify({
            "translations": store.get_chapter_translations(book_hash, chapter_index),
            "highlights": store.get_highlights(book_hash, chapter_index),
            "result": result,
        })

    @app.post("/api/books/<book_hash>/translate")
    def start_translate(book_hash):
        """启动全文翻译（后台线程）。"""
        with jobs_lock:
            if not store.get_book(book_hash):
                return jsonify(error="书不存在。"), 404
            job = jobs.get(book_hash)
            if job and job["progress"]["status"] == "running":
                return jsonify(job["progress"])  # 已在翻译中
            stats = store.stats(book_hash)
            cancel = threading.Event()
            progress = {
                "status": "running",
                "total": stats["total"],
                "done": stats["done"],
                "failed": stats["failed"],
                "message": "正在准备术语表…",
            }
            jobs[book_hash] = {"cancel": cancel, "progress": progress}

        translator = app.config["TRANSLATOR"]

        def worker():
            with jobs_lock:
                jobs_lock.wait_for(lambda: book_hash not in chapter_jobs or cancel.is_set())
            _run_translation(translator, book_hash, cancel, progress)

        threading.Thread(target=worker, daemon=True).start()
        return jsonify(progress)

    @app.get("/api/books/<book_hash>/translate/progress")
    def translate_progress(book_hash):
        with jobs_lock:
            job = jobs.get(book_hash)
        if job:
            return jsonify(job["progress"])
        # 没有正在跑的任务：返回数据库里的静态进度
        stats = store.stats(book_hash)
        status = "done" if stats["total"] and stats["done"] + stats["failed"] >= stats["total"] else "idle"
        return jsonify({"status": status, "total": stats["total"],
                        "done": stats["done"], "failed": stats["failed"], "message": ""})

    @app.post("/api/books/<book_hash>/translate/cancel")
    def cancel_translate(book_hash):
        with jobs_lock:
            job = jobs.get(book_hash)
            if job and job["progress"]["status"] == "running":
                job["cancel"].set()
                job["progress"]["message"] = "正在停止…"
                jobs_lock.notify_all()
                return jsonify({"ok": True})
        return jsonify({"ok": False, "message": "没有正在进行的任务。"})

    # ------------------------------------------------------------------
    # 设置：翻译模型（选择厂商 + 填 API）
    # ------------------------------------------------------------------
    @app.get("/api/settings")
    def get_settings():
        """返回当前的大模型配置，供「设置」面板回填表单。"""
        return jsonify({
            "api_key": cfg.api_key,
            "base_url": cfg.base_url,
            "model": cfg.model,
            "theme": cfg.default_theme,
            # 查词引擎（与全文翻译解耦）
            "lookup_engine": cfg.lookup_engine,
            "lookup_api_key": cfg.lookup_api_key,
            "lookup_base_url": cfg.lookup_base_url,
            "lookup_model": cfg.lookup_model,
            "lookup_effective": app.config["TRANSLATOR"].lookup_engine_name,
        })

    @app.post("/api/theme")
    def save_theme_setting():
        """保存主题到 config.ini：重启后仍然保持深色 / 浅色。"""
        body = request.get_json(silent=True) or {}
        theme = (body.get("theme") or "").strip().lower()
        if theme not in ("light", "dark"):
            return jsonify({"error": "主题只能是 light 或 dark。"}), 400
        try:
            with _CONFIG_LOCK:
                save_theme(config_path, theme)
                cfg.default_theme = theme
        except OSError as exc:
            return jsonify({"error": f"保存主题失败：{exc}"}), 500
        return jsonify({"ok": True, "theme": theme})

    @app.post("/api/settings")
    def save_settings():
        """
        保存大模型配置：写回 config.ini，并**立即生效**（重建 Translator，无需重启服务）。
        用户是零基础使用者，所以值要校验、错误信息都用中文。

        同时支持保存「查词引擎」（[lookup] 段）：
        全文翻译用本地模型时，查词仍走云端，才有音标 / 词性 / 例句。
        """
        body = request.get_json(silent=True) or {}
        api_key = (body.get("api_key") or "").strip()
        base_url = (body.get("base_url") or "").strip().rstrip("/")
        model = (body.get("model") or "").strip()

        if not api_key or api_key == "sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx":
            return jsonify({"error": "请填写 API Key。"}), 400
        if not base_url.startswith(("http://", "https://")):
            return jsonify({"error": "Base URL 要以 http:// 或 https:// 开头（通常以 /v1 结尾）。"}), 400
        if not model:
            return jsonify({"error": "请填写模型名。"}), 400

        idle = body.get("idle_minutes")
        if "idle_minutes" in body and (type(idle) is not int or idle not in IDLE_MINUTES):
            return jsonify(error="请选择有效的空闲时间。"), 400
        # ---- 查词引擎（可选：前端没传就保持原样）----
        lookup_engine = None
        lookup_key = lookup_url = lookup_model = None
        if "lookup_engine" in body:
            lookup_engine = (body.get("lookup_engine") or "same").strip().lower()
            if lookup_engine not in ("cloud", "same"):
                return jsonify({"error": "查词引擎只能是 cloud 或 same。"}), 400
            lookup_key = (body.get("lookup_api_key") or "").strip()
            lookup_url = (body.get("lookup_base_url") or "").strip().rstrip("/")
            lookup_model = (body.get("lookup_model") or "").strip()
            if lookup_engine == "cloud":
                if not lookup_key:
                    return jsonify({"error": "查词引擎选了「云端」，请填写查词用的 API Key。"}), 400
                if not lookup_url.startswith(("http://", "https://")):
                    return jsonify(
                        {"error": "查词的 Base URL 要以 http:// 或 https:// 开头。"}), 400
                if not lookup_model:
                    return jsonify({"error": "查词引擎选了「云端」，请填写模型名。"}), 400

        try:
            with _CONFIG_LOCK:
                lookup = None
                if lookup_engine is not None:
                    lookup = dict(engine=lookup_engine, api_key=lookup_key, base_url=lookup_url,
                                  model=lookup_model)
                save_api_settings(config_path, api_key, base_url, model, lookup, idle)
                fresh = load_config(config_path)
                for name in ("api_key", "base_url", "model", "idle_minutes",
                             "lookup_engine", "lookup_api_key",
                             "lookup_base_url", "lookup_model", "vision_api_key", "vision_base_url"):
                    setattr(cfg, name, getattr(fresh, name))
                app.config["TRANSLATOR"] = Translator(cfg, store)
        except ConfigError as exc:
            return jsonify(error=str(exc)), 400
        except OSError as exc:
            return jsonify({"error": f"写入 config.ini 失败：{exc}"}), 500

        return jsonify({
            "ok": True,
            "lookup_effective": app.config["TRANSLATOR"].lookup_engine_name,
        })

    @app.post("/api/settings/test")
    def test_settings():
        """用表单里的配置发一次最小请求，验证 Key / 地址 / 模型是否可用（不保存）。

        body.target == "lookup" 时测的是「查词引擎」那套配置。
        """
        body = request.get_json(silent=True) or {}
        target = (body.get("target") or "").strip().lower()
        if target == "lookup":
            api_key = (body.get("lookup_api_key") or "").strip()
            base_url = (body.get("lookup_base_url") or "").strip().rstrip("/")
            model = (body.get("lookup_model") or "").strip()
            if not (api_key and base_url and model):
                return jsonify({"error": "请先填完整查词的 API Key / Base URL / 模型名。"}), 400
        else:
            api_key = (body.get("api_key") or "").strip()
            base_url = (body.get("base_url") or "").strip().rstrip("/")
            model = (body.get("model") or "").strip()
            if not (api_key and base_url and model):
                return jsonify({"error": "请先填完整 API Key / Base URL / 模型名。"}), 400
        try:
            return jsonify({"ok": True, "message": test_connection(api_key, base_url, model)})
        except FatalAPIError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"连接失败：{exc}"}), 500

    # ------------------------------------------------------------------
    # 标注：书签 / 笔记 / 划线
    # ------------------------------------------------------------------
    @app.get("/api/books/<book_hash>/annotations")
    def list_annotations(book_hash):
        anno_type = request.args.get("type")
        return jsonify(store.list_annotations(book_hash, anno_type))

    @app.post("/api/books/<book_hash>/annotations")
    def add_annotation(book_hash):
        body = request.get_json(silent=True) or {}
        anno_type = body.get("type")
        if anno_type not in (ANNO_BOOKMARK, ANNO_HIGHLIGHT, ANNO_NOTE):
            return jsonify({"error": "标注类型非法。"}), 400
        if not store.get_book(book_hash):
            return jsonify(error="书不存在。"), 404
        if any(body.get(k) is not None and (type(body[k]) is not int or not 0 <= body[k] < 2**63)
               for k in ("chapter_index", "seg_index", "start", "end")):
            return jsonify(error="标注位置无效。"), 400
        anno_id = store.add_annotation(
            book_hash=book_hash,
            chapter_index=body.get("chapter_index") or 0,
            seg_index=body.get("seg_index"),
            anno_type=anno_type,
            text=body.get("text", ""),
            note=body.get("note", ""),
            char_start=body.get("start"),
            char_end=body.get("end"),
        )
        return jsonify({"id": anno_id})

    @app.delete("/api/annotations/<int:anno_id>")
    def delete_annotation(anno_id):
        store.delete_annotation(anno_id)
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # 阅读进度（存本地库，云端同步的数据源）
    # 以前只记在浏览器 localStorage：换设备 / 换端口就丢，也没法同步。
    # ------------------------------------------------------------------
    @app.post("/api/books/<book_hash>/progress")
    def save_progress(book_hash):
        if not store.get_book(book_hash):
            return jsonify(error="书不存在。"), 404
        body = request.get_json(silent=True) or {}
        try:
            chapter_index = int(body.get("chapter_index") or 0)
        except (TypeError, ValueError):
            chapter_index = 0
        # 没传的字段沿用库里的旧值：只报章节号的心跳（老客户端 / 朗读等场景）
        # 不该把已经记好的段锚点冲成 null，否则"回到上次位置"就失效了。
        prev = store.get_progress(book_hash) or {}
        if "seg_index" in body:
            try:
                seg_index = int(body["seg_index"]) if body["seg_index"] is not None else None
            except (TypeError, ValueError):
                seg_index = prev.get("seg_index")
        else:
            seg_index = prev.get("seg_index")
        if "percent" in body:
            try:
                percent = float(body.get("percent") or 0)
            except (TypeError, ValueError):
                percent = float(prev.get("percent") or 0)
        else:
            percent = float(prev.get("percent") or 0)
        if not math.isfinite(percent) or not 0 <= percent <= 1:
            return jsonify(error="阅读进度应在 0 到 1 之间。"), 400
        store.set_progress(book_hash, chapter_index, seg_index, percent)
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # 本地翻译模型：给设置面板列出"装了哪些模型 / 服务在不在跑"
    # ------------------------------------------------------------------
    @app.get("/api/local-llm")
    def local_llm_info():
        cfg_local = app.config["CFG"]
        # db_path 是 <软件目录>/state/reader.db，往上两层就是软件目录
        base = os.path.dirname(os.path.dirname(os.path.abspath(cfg_local.db_path)))
        root = os.path.join(base, "local-llm")
        models_dir = os.path.join(root, "models")
        models = []
        try:
            for name in sorted(os.listdir(models_dir)):
                if not name.lower().endswith(".gguf"):
                    continue
                size = os.path.getsize(os.path.join(models_dir, name))
                models.append({
                    "file": name,
                    "label": _gguf_label(name),
                    "size_mb": round(size / 1048576),
                })
        except OSError:
            pass

        from local_llm import port_open, is_warming, is_sleeping
        base_url = (cfg_local.base_url or "")
        is_local = "127.0.0.1" in base_url or "localhost" in base_url
        port = 8080
        try:
            from urllib.parse import urlparse
            u = urlparse(base_url)
            if is_local and u.port:
                port = u.port
        except Exception:
            pass

        running = port_open("127.0.0.1", port, timeout=.06)
        warming = is_warming(port)
        return jsonify({
            "installed": bool(models),
            "idle_minutes": cfg_local.idle_minutes,
            "sleeping": bool(cfg_local.idle_minutes and running and not warming and is_sleeping(port)),
            "models": models,
            "running": running,
            "warming": warming,
            "port": port,
            "base_url": f"http://127.0.0.1:{port}/v1",
            "current_local": is_local,
            "current_model": cfg_local.model,
        })

    @app.post("/api/local-llm/start")
    def local_llm_start():
        """设置面板里手动点「启动本地服务」：立刻拉起并等它就绪。"""
        import local_llm as _llm

        cfg_local = app.config["CFG"]
        base = os.path.dirname(os.path.dirname(os.path.abspath(cfg_local.db_path)))
        port = 8080
        try:
            from urllib.parse import urlparse
            u = urlparse(cfg_local.base_url or "")
            if u.hostname in ("127.0.0.1", "localhost", "::1") and u.port:
                port = u.port
        except Exception:
            pass
        if not os.path.isfile(_llm.llama_exe(base)) or not _llm.first_model(base):
            return jsonify({"error": "没找到 llama-server.exe 或模型文件（local-llm 目录不完整）。"}), 400
        ok = _llm.start(base, port, cfg_local.model or "", wait=60,
                        idle_minutes=cfg_local.idle_minutes)
        if not ok:
            return jsonify({"error": "本地服务没能启动，详见 local-llm/server.log"}), 500
        return jsonify({"ok": True, "port": port})

    @app.get("/api/progress")
    def list_progress():
        """一次返回所有书的进度，书架渲染时不用逐本请求。"""
        return jsonify(store.list_progress())

    # ------------------------------------------------------------------
    # 界面偏好（主题 / 字号 / 行距…）：存库才能跟着账号走
    # ------------------------------------------------------------------
    @app.get("/api/prefs")
    def get_prefs():
        return jsonify({k: v["value"] for k, v in store.list_app_kv().items()})

    @app.post("/api/prefs")
    def save_prefs():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"error": "格式不对，需要 JSON 对象。"}), 400
        for key, value in body.items():
            if not isinstance(key, str) or len(key) > 64:
                continue
            store.set_app_kv(key, value)
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # 账号 + 云端同步
    # ------------------------------------------------------------------
    def _cloud():
        return app.config["CLOUD"]

    def _cloud_guard(fn):
        """把所有云端异常转成 {error: 中文}，前端直接弹出来即可。"""
        try:
            return jsonify(fn())
        except (AuthError, NetworkError, CloudError) as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:  # noqa: BLE001 - 兜底，别让 500 变成白屏
            app.logger.exception("云端操作失败")
            return jsonify({"error": f"云端操作失败：{exc}"}), 500

    @app.get("/api/cloud/status")
    def cloud_status():
        def _status():
            data = _cloud().status()
            data["enabled"] = bool(getattr(cfg, "sync_enabled", True))
            return data
        return _cloud_guard(_status)

    @app.post("/api/cloud/config")
    def cloud_config():
        """
        在界面里填云端地址 / 密钥（安卓版必需：config.ini 在应用私有目录里，
        用户拿不到文件）。保存后立刻生效，不用重启。
        """
        body = request.get_json(silent=True) or {}
        url = (body.get("url") or "").strip().rstrip("/")
        key = (body.get("key") or "").strip()
        if not url.startswith(("http://", "https://")):
            if "@" in url and "." in url:
                return jsonify({"error": "这里要填的是云端地址（https:// 开头），不是邮箱。邮箱填在下面的「邮箱」框里。"}), 400
            return jsonify({"error": "地址要以 http:// 或 https:// 开头（形如 https://xxx.supabase.co）。"}), 400
        if not key:
            return jsonify({"error": "请填写 anon / public key。"}), 400

        cfg_path = getattr(cfg, "config_path", "") or ""
        try:
            if cfg_path:
                with _CONFIG_LOCK:
                    save_cloud_settings(cfg_path, url, key)
        except ConfigError as exc:
            return jsonify(error=str(exc)), 400
        except OSError as exc:
            return jsonify({"error": f"写入 config.ini 失败：{exc}"}), 500

        cfg.supabase_url, cfg.supabase_anon_key = url, key
        engine = _cloud()
        engine.reconfigure(url, key)
        return jsonify(engine.status())

    @app.post("/api/cloud/login")
    def cloud_login():
        body = request.get_json(silent=True) or {}
        return _cloud_guard(
            lambda: _cloud().login(body.get("email", ""), body.get("password", ""))
        )

    @app.post("/api/cloud/register")
    def cloud_register():
        body = request.get_json(silent=True) or {}
        return _cloud_guard(
            lambda: _cloud().register(body.get("email", ""), body.get("password", ""))
        )

    @app.post("/api/cloud/logout")
    def cloud_logout():
        return _cloud_guard(lambda: _cloud().logout())

    @app.post("/api/cloud/sync")
    def cloud_sync():
        body = request.get_json(silent=True) or {}
        full = bool(body.get("full"))
        return _cloud_guard(lambda: _cloud().sync(full=full))

    # ------------------------------------------------------------------
    # 安卓版：应用内检查更新
    # 构建时生成的 version.json 会同时打进 APK 和上传到 Release，
    # 比对两个 built_at 就知道有没有新版本，避免依赖 GitHub API 限流。
    # ------------------------------------------------------------------
    @app.get("/api/app/update")
    def check_app_update():
        import time
        import urllib.request

        apk_url = ("https://github.com/zihangchu301-source/Yidu/releases/"
                   "download/android-latest/yidu-1.0-debug.apk")
        version_url = ("https://github.com/zihangchu301-source/Yidu/releases/"
                       "download/android-latest/version.json")

        home = os.environ.get("YIDU_HOME", "")
        local_path = os.path.join(home, "version.json") if home else ""
        local = {}
        try:
            if local_path and os.path.isfile(local_path):
                with open(local_path, encoding="utf-8") as fh:
                    local = json.load(fh)
        except (OSError, ValueError):
            local = {}

        # 国内网络偶尔抖动：多给点时间并重试一次，别动不动就"检查失败"
        remote = None
        last_err = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    f"{version_url}?t={int(time.time())}{attempt}",
                    headers={"User-Agent": "YiduReader/1.0",
                             "Cache-Control": "no-cache", "Pragma": "no-cache"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    remote = json.loads(resp.read().decode("utf-8", "replace"))
                break
            except Exception as exc:
                last_err = exc
        if not isinstance(remote, dict) or not remote.get("built_at"):
            return jsonify({
                "has_update": False,
                "error": f"无法连接更新服务器：{last_err.__class__.__name__ if last_err else '返回内容异常'}",
            })

        local_at = local.get("built_at", "")
        remote_at = remote.get("built_at", "")
        # 本地版本信息缺失（极老版本升上来 / 文件被清理）：绝不能当成"有更新"。
        # 否则每次检查都提示新版 → 反复下载同一个包 → 安装器说"已安装相同版本"，
        # 用户看到的就是"要装两次才行"。
        if not local:
            return jsonify({
                "has_update": False,
                "local_built_at": "未知",
                "local_version": "",
                "note": "本地版本信息缺失，如确认有新版本请手动下载",
            })
        # 优先用递增的版本号判断（不受设备时间影响）；老格式才退回时间比较
        local_code = int(local.get("version_code") or 0)
        remote_code = int(remote.get("version_code") or 0)
        if remote_code > 0 and local_code > 0:
            has_update = remote_code > local_code
        else:
            has_update = bool(remote_at and remote_at > local_at)

        # 优先用每版独立的 yidu-<版本>.apk，固定文件名容易被 CDN 缓存成旧包
        download_url = remote.get("apk") or f"{apk_url}?v={remote_at or int(time.time())}"
        return jsonify({
            "has_update": has_update,
            "local_built_at": local_at or "未知",
            "remote_built_at": remote_at or "未知",
            "local_version": local.get("version_name", "") or "未知",
            "version": remote.get("version_name", "") or "未知",
            "size_mb": remote.get("size_mb", 0),
            "url": download_url,
            "fixed_url": apk_url,
        })

    return app


# ======================================================================
# 全文翻译的后台任务
# ======================================================================
def _run_translation(translator: Translator, book_hash: str,
                     cancel: threading.Event, progress: dict) -> None:
    """在后台线程里跑完整本书的翻译，并把进度写进 progress 字典。"""

    def on_progress(done: int, failed: int, total: int) -> None:
        progress.update(done=done, failed=failed, total=total,
                        message="正在停止…" if cancel.is_set() else "正在翻译…")

    try:
        if cancel.is_set():
            progress.update(status="cancelled", message="已停止")
            return
        result = translator.translate_book(book_hash, cancel, on_progress)
        if result["cancelled"] or cancel.is_set():
            status, message = "cancelled", "已停止，可从断点继续。"
        else:
            status = "done"
            message = (f"翻译完成，共 {result['done']} 段"
                       + (f"，{result['failed']} 段失败。" if result["failed"] else "。"))
        progress.update(status=status, message=message, done=result["done"],
                        failed=result["failed"], total=result["total"])
    except FatalAPIError as exc:
        progress.update(status="error", message=str(exc))
    except Exception as exc:
        progress.update(status="error", message=f"翻译过程中出错：{exc}")
