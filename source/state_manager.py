# -*- coding: utf-8 -*-
"""
state_manager.py —— 数据层（本地 SQLite 数据库）
================================================
职责：整个程序所有“需要保存下来的东西”都放在这里：
    1. books        书库：导入了哪些书
    2. segments     翻译缓存/进度：每一小段原文 + 译文 + 状态（断点续传靠它）
    3. meta         按书维度的元数据：术语表、前文摘要
    4. phrase_cache 点词/句翻译的缓存（同一个词查第二次不再花钱）
    5. annotations  书签 / 笔记 / 划线

设计要点（方便其它 AI / 人修改）：
    * 只暴露 Store 这一个类，所有 SQL 都收在类内部，其它模块不写 SQL。
    * 线程安全：多线程翻译时会并发写入，所有写操作都加锁串行化。
    * 段落状态三态：pending（待译）/ done（已完成）/ failed（已失败）。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime
from typing import Dict, List, Optional

# 段落状态常量
STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

# 标注类型常量
ANNO_BOOKMARK = "bookmark"
ANNO_HIGHLIGHT = "highlight"
ANNO_NOTE = "note"


def _now() -> str:
    """当前时间字符串（秒级）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def compute_book_hash(epub_path: str) -> str:
    """计算 EPUB 文件内容的 sha1，作为这本书的全局唯一标识。"""
    sha1 = hashlib.sha1()
    with open(epub_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha1.update(chunk)
    return sha1.hexdigest()


def hash_text(text: str) -> str:
    """把一段文本转成 hash，用作点词/句翻译缓存的键。"""
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()


def dictionary_key(word: str, engine: str = "") -> str:
    prefix = f"dict|{engine}|" if engine else "dict|"
    return hash_text(prefix + word.lower())


def detect_language(texts: List[str]) -> str:
    """
    按抽样文本判断书的语种：中文字符占比 >= 30% 判为中文（zh），否则英文（en）。
    中文书不需要翻译，阅读器会隐藏所有翻译入口（语言开关 / 全文翻译 / 翻译按钮）。
    """
    total = cjk = 0
    for t in texts:
        for ch in t or "":
            total += 1
            if "\u4e00" <= ch <= "\u9fff":
                cjk += 1
    return "zh" if total and cjk / total >= 0.3 else "en"


class Store:
    """本地数据库的统一入口（线程安全）。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        # check_same_thread=False：允许跨线程使用同一连接；写入由 _lock 保护
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._progress_cache = None
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ==================================================================
    # 建表
    # ==================================================================
    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                -- ① 书库
                CREATE TABLE IF NOT EXISTS books (
                    book_hash     TEXT PRIMARY KEY,
                    title         TEXT,
                    author        TEXT,
                    cover         TEXT,            -- 封面文件名，可为空
                    chapter_count INTEGER,
                    seg_count     INTEGER,
                    language      TEXT,            -- 语种：en=英文 / zh=中文（中文书不显示翻译）
                    added_at      TEXT,
                    total_read_seconds INTEGER DEFAULT 0   -- 这本书累计读了多少秒
                );

                -- ② 段落翻译缓存 / 进度
                CREATE TABLE IF NOT EXISTS segments (
                    book_hash     TEXT NOT NULL,
                    seg_index     INTEGER NOT NULL,   -- 全书自增序号（与前端 data-i 对齐）
                    chapter_index INTEGER,            -- 所属章节序号
                    source        TEXT,               -- 原文
                    translated    TEXT,               -- 译文
                    status        TEXT DEFAULT 'pending',
                    updated_at    TEXT,
                    PRIMARY KEY (book_hash, seg_index)
                );

                CREATE INDEX IF NOT EXISTS segments_status ON segments(book_hash, status);
                CREATE INDEX IF NOT EXISTS segments_chapter ON segments(book_hash, chapter_index, seg_index);

                -- ③ 按书维度的元数据（术语表 / 摘要）
                CREATE TABLE IF NOT EXISTS meta (
                    book_hash TEXT NOT NULL,
                    key       TEXT NOT NULL,
                    value     TEXT,
                    PRIMARY KEY (book_hash, key)
                );

                -- ④ 点词/句翻译缓存
                CREATE TABLE IF NOT EXISTS phrase_cache (
                    text_hash  TEXT PRIMARY KEY,
                    source     TEXT,
                    translated TEXT,
                    updated_at TEXT
                );

                -- ⑤ 书签 / 笔记 / 划线
                -- char_start / char_end：划线在“该段原文”里的起止字符位置。
                --   这样划线只覆盖用户真正选中的那几个字，而不是整段。
                CREATE TABLE IF NOT EXISTS annotations (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_hash     TEXT NOT NULL,
                    chapter_index INTEGER,
                    seg_index     INTEGER,
                    type          TEXT NOT NULL,      -- bookmark / highlight / note
                    text          TEXT,               -- 摘录的文字
                    note          TEXT,               -- 笔记内容
                    char_start    INTEGER,            -- 划线起始位置（段内字符偏移）
                    char_end      INTEGER,            -- 划线结束位置（段内字符偏移）
                    created_at    TEXT
                );

                -- ⑥ 词典查词记录（只记查过哪些词，不存释义 —— 释义在 phrase_cache 里）
                -- word 用 NOCASE：Apple 和 apple 算同一个词，只留一条。
                -- book_hash：在**哪本书里**查的 —— 词典面板按这本书分格显示，方便整理
                --            （没记到的老记录为 NULL，前端归到「（未分类）」）。
                CREATE TABLE IF NOT EXISTS dict_history (
                    word      TEXT PRIMARY KEY COLLATE NOCASE,
                    looked_at TEXT,
                    book_hash TEXT,
                    chapter_index INTEGER,   -- 在哪一章查的（点词条跳回原文用）
                    seg_index     INTEGER    -- 在哪一段查的（全书自增的 data-i）
                );

                -- ⑦ 阅读进度（从 localStorage 搬进数据库，云端同步才有东西可传）
                -- seg_index 是全书自增锚点，换设备后同一本书能精确回到那一句。
                CREATE TABLE IF NOT EXISTS reading_progress (
                    book_hash     TEXT PRIMARY KEY,
                    chapter_index INTEGER DEFAULT 0,
                    seg_index     INTEGER,
                    percent       REAL DEFAULT 0,   -- 本章滚动比例 0~1，加载完再精调
                    updated_at    TEXT
                );

                -- ⑧ 全局键值（主题、字号、行距等界面偏好；不属于任何一本书）
                CREATE TABLE IF NOT EXISTS app_kv (
                    key        TEXT PRIMARY KEY,
                    value      TEXT,
                    updated_at TEXT
                );

                -- ⑧-b 阅读时长分设备记账
                -- 为什么要分设备：reading time 是"这台设备上累计读了多少秒"，
                -- 两台设备各读各的，直接相加会重复累加、取最大值又会丢掉另一台。
                -- 所以每台设备认领自己那一格，展示时求和；同步时按设备取较大值合并。
                CREATE TABLE IF NOT EXISTS read_time_dev (
                    book_hash  TEXT NOT NULL,
                    device_id  TEXT NOT NULL,
                    seconds    INTEGER DEFAULT 0,
                    PRIMARY KEY (book_hash, device_id)
                );

                -- ⑨ 同步记账：每条记录上次同步时的内容指纹 + 云端时间
                -- 靠"指纹变了 = 本地改过"判断要不要上传，不用给每张业务表加列。
                CREATE TABLE IF NOT EXISTS sync_meta (
                    kind       TEXT NOT NULL,
                    key        TEXT NOT NULL,
                    remote_at  TEXT,          -- 云端 updated_at（增量拉取水位）
                    local_hash TEXT,          -- 上次同步成功时的内容指纹
                    PRIMARY KEY (kind, key)
                );

                -- ⑪ 图片翻译缓存：图片内容 hash → 识别出的英文/中文/坐标 JSON。
                --    空数组也存（纯照片图），免得每次打开都重复调用视觉模型花钱。
                --    和翻译缓存一样只存本机、不同步（见 docs/cloud-sync.md 的取舍）。
                CREATE TABLE IF NOT EXISTS image_translations (
                    image_key  TEXT PRIMARY KEY,   -- 图片字节的 sha256
                    items      TEXT,               -- JSON 数组（可为空数组）
                    updated_at TEXT
                );

                -- ⑩ 删除墓碑：本地删掉的行不能凭空消失，否则下次同步会从云端"复活"。
                CREATE TABLE IF NOT EXISTS sync_tombstone (
                    kind       TEXT NOT NULL,
                    key        TEXT NOT NULL,
                    deleted_at TEXT,
                    PRIMARY KEY (kind, key)
                );
                """
            )
            # 兼容旧数据库：老版本的 annotations 表没有这两个列，自动补上
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(annotations)")}
            if "char_start" not in cols:
                self._conn.execute("ALTER TABLE annotations ADD COLUMN char_start INTEGER")
            if "char_end" not in cols:
                self._conn.execute("ALTER TABLE annotations ADD COLUMN char_end INTEGER")
            # 兼容旧数据库：dict_history 表补 book_hash 列（按书分格显示查词记录）
            dcols = {r["name"] for r in self._conn.execute("PRAGMA table_info(dict_history)")}
            if "book_hash" not in dcols:
                self._conn.execute("ALTER TABLE dict_history ADD COLUMN book_hash TEXT")
            # 兼容旧数据库：补「查词位置」列（点词条跳回原文里的那句话；老记录为 NULL）
            if "chapter_index" not in dcols:
                self._conn.execute(
                    "ALTER TABLE dict_history ADD COLUMN chapter_index INTEGER"
                )
            if "seg_index" not in dcols:
                self._conn.execute(
                    "ALTER TABLE dict_history ADD COLUMN seg_index INTEGER"
                )
            # 兼容旧数据库：books 表补 language 列（中文书不显示翻译功能）
            bcols = {r["name"] for r in self._conn.execute("PRAGMA table_info(books)")}
            if "language" not in bcols:
                self._conn.execute("ALTER TABLE books ADD COLUMN language TEXT")
            # 兼容旧数据库：books 表补阅读时长列（书架显示读了多久）
            if "total_read_seconds" not in bcols:
                self._conn.execute(
                    "ALTER TABLE books ADD COLUMN total_read_seconds INTEGER DEFAULT 0"
                )
            # 兼容旧数据库：annotations 补 uid 列。
            # 本地 id 是自增的，两台设备上同一个笔记会拿到不同 id，没法对齐；
            # 所以每条标注给一个与设备无关的 uid，云端按 uid 合并。
            if "uid" not in cols:
                self._conn.execute("ALTER TABLE annotations ADD COLUMN uid TEXT")
            self._conn.execute(
                "UPDATE annotations SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL"
            )
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_annotations_uid ON annotations(uid)"
            )
            # 老库升级：以前只有 books.total_read_seconds 一个总数，
            # 现在改成按设备记账。把历史总数认领给本机，否则第一次心跳
            # 重算总分时会把以前读的时长清零。
            # 条件里的 NOT EXISTS 保证只认领一次：一旦有了账本（本机的或同步来的）
            # 就不再重复认领，避免把别的设备的时长算到自己头上。
            self._conn.execute(
                """
                INSERT INTO read_time_dev (book_hash, device_id, seconds)
                SELECT b.book_hash, ?, COALESCE(b.total_read_seconds, 0)
                FROM books b
                WHERE COALESCE(b.total_read_seconds, 0) > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM read_time_dev t WHERE t.book_hash = b.book_hash
                  )
                """,
                (self.device_id(),),
            )
            self._conn.commit()

    # ==================================================================
    # ① 书库
    # ==================================================================
    def add_book(
        self,
        book_hash: str,
        title: str,
        author: str,
        cover: Optional[str],
        chapter_count: int,
        seg_count: int,
        language: Optional[str] = None,
    ) -> None:
        """登记一本书（重复导入同一本会更新信息）。language：en / zh。"""
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO books
                    (book_hash, title, author, cover, chapter_count, seg_count, language, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (book_hash, title, author, cover, chapter_count, seg_count, language, _now()),
            )
            self._conn.commit()

    def list_books(self) -> List[dict]:
        """返回书库列表（新导入的排前面）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM books ORDER BY added_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def translation_counts(self) -> dict:
        """按状态汇总。别的窗口提交会改变 data_version，本连接写段落时主动失效。"""
        with self._lock:
            version = self._conn.execute("PRAGMA data_version").fetchone()[0]
            if self._progress_cache is None or self._progress_cache[0] != version:
                counts = {}
                for key, status, count in self._conn.execute(
                    "SELECT book_hash, status, COUNT(*) FROM segments GROUP BY book_hash, status"
                ):
                    row = counts.setdefault(key, {"total": 0, "done": 0, "failed": 0})
                    row["total"] += count
                    if status in (STATUS_DONE, STATUS_FAILED):
                        row[status] = count
                self._progress_cache = (version, counts)
            return self._progress_cache[1]

    def get_book(self, book_hash: str) -> Optional[dict]:
        """按 hash 取一本书的信息。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM books WHERE book_hash = ?", (book_hash,)
            ).fetchone()
        return dict(row) if row else None

    def set_language(self, book_hash: str, language: str) -> None:
        """补记一本书的语种（老书启动回填用）。"""
        with self._lock:
            self._conn.execute(
                "UPDATE books SET language = ? WHERE book_hash = ?", (language, book_hash)
            )
            self._conn.commit()

    def device_id(self) -> str:
        """
        本机的一个稳定标识（首次调用时生成，存在 app_kv 里）。
        只用来区分"这几秒时长是哪台设备读的"，不含任何个人信息。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM app_kv WHERE key = 'device_id'"
            ).fetchone()
            if row and row["value"]:
                return json.loads(row["value"])
            new_id = uuid.uuid4().hex[:12]
            self._upsert(
                "app_kv",
                {"key": "device_id"},
                {"value": json.dumps(new_id), "updated_at": _now()},
            )
            return new_id

    def read_times_by_device(self, book_hash: str) -> dict:
        """{device_id: seconds} —— 这本书在各设备上各读了多少。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id, seconds FROM read_time_dev WHERE book_hash = ?",
                (book_hash,),
            ).fetchall()
        return {r["device_id"]: int(r["seconds"] or 0) for r in rows}

    def _recalc_total_read(self, book_hash: str) -> int:
        """把 books.total_read_seconds 重算成各设备之和（调用方持锁）。"""
        row = self._conn.execute(
            "SELECT COALESCE(SUM(seconds), 0) AS total FROM read_time_dev WHERE book_hash = ?",
            (book_hash,),
        ).fetchone()
        total = int(row["total"] or 0)
        self._conn.execute(
            "UPDATE books SET total_read_seconds = ? WHERE book_hash = ?",
            (total, book_hash),
        )
        return total

    def merge_read_times(self, book_hash: str, remote: dict) -> None:
        """
        合并云端带来的「各设备时长」：同一设备取较大值（本机不会更小），
        然后把总分重算。两台设备交替阅读时总时长 = 两边之和，正是想要的。
        """
        if not isinstance(remote, dict) or not remote:
            return
        with self._lock:
            for dev, secs in remote.items():
                try:
                    secs = int(secs or 0)
                except (TypeError, ValueError):
                    continue
                if secs <= 0 or not isinstance(dev, str):
                    continue
                row = self._conn.execute(
                    "SELECT seconds FROM read_time_dev WHERE book_hash = ? AND device_id = ?",
                    (book_hash, dev),
                ).fetchone()
                if row and int(row["seconds"] or 0) >= secs:
                    continue
                self._upsert(
                    "read_time_dev",
                    {"book_hash": book_hash, "device_id": dev},
                    {"seconds": secs},
                )
            self._recalc_total_read(book_hash)

    def set_book_cover(self, book_hash: str, cover: str) -> None:
        """补一本书的封面文件名（同步过来的书没有封面，导入正文时补上）。"""
        with self._lock:
            self._conn.execute(
                "UPDATE books SET cover = ? WHERE book_hash = ?", (cover, book_hash)
            )

    def add_read_seconds(self, book_hash: str, seconds: int) -> None:
        """给一本书的阅读时长累加秒数（前端每 30 秒心跳上报一次）。"""
        if seconds <= 0:
            return
        with self._lock, self._conn:
            # 先记到本设备的账本上，再按"各设备之和"刷新总分
            me = self.device_id()
            # 先写再读，SQLite 将不同窗口的增量串行化，避免覆盖另一窗口的心跳。
            self._conn.execute(
                "INSERT OR IGNORE INTO read_time_dev (book_hash, device_id, seconds) VALUES (?, ?, 0)",
                (book_hash, me),
            )
            self._conn.execute(
                "UPDATE read_time_dev SET seconds=seconds+? WHERE book_hash=? AND device_id=?",
                (seconds, book_hash, me),
            )
            self._recalc_total_read(book_hash)

    def total_read_seconds(self) -> int:
        """全书库累计阅读秒数（书架统计条的总时长用）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(total_read_seconds), 0) AS t FROM books"
            ).fetchone()
        return int(row["t"])

    def backfill_languages(self) -> None:
        """
        给没有语种记录的老书回填 language：
        从 segments 里抽几段正文，按中文字符占比判断。只处理 language 为空的书。
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT book_hash FROM books WHERE language IS NULL OR language = ''"
            ).fetchall()
        for r in rows:
            with self._lock:
                seg_rows = self._conn.execute(
                    "SELECT source FROM segments "
                    "WHERE book_hash = ? AND LENGTH(source) >= 8 "
                    "ORDER BY seg_index LIMIT 40",
                    (r["book_hash"],),
                ).fetchall()
            if not seg_rows:
                continue  # 一段文本都抽不到（可能是坏书），下次启动再试
            self.set_language(r["book_hash"], detect_language([x["source"] for x in seg_rows]))

    def delete_book(self, book_hash: str) -> None:
        """删除一本书及其全部关联数据。"""
        with self._lock:
            self._progress_cache = None
            # 先记墓碑再删：删完就查不到 uid 了，云端那边会以为这些笔记还在
            self._add_tombstone("book", book_hash)
            for row in self._conn.execute(
                "SELECT uid FROM annotations WHERE book_hash = ? AND uid IS NOT NULL",
                (book_hash,),
            ).fetchall():
                self._add_tombstone("annotation", row["uid"])
            for table in ("books", "segments", "meta", "annotations", "read_time_dev", "reading_progress"):
                self._conn.execute(f"DELETE FROM {table} WHERE book_hash = ?", (book_hash,))
            self._conn.commit()

    # ==================================================================
    # ② 段落（翻译缓存 / 断点续传）
    # ==================================================================
    def register_import(self, book_hash, data, cover, language):
        """一本书的书目和段落一次提交。补书时保留原进度、时长、封面和标注。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO books (book_hash, title, author, cover, chapter_count, "
                "seg_count, language, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (book_hash, data["title"], data["author"], cover, len(data["chapters"]),
                 len(data["segments"]), language, _now()),
            )
            self._conn.execute(
                "UPDATE books SET chapter_count=?, seg_count=?, language=COALESCE(language, ?), "
                "cover=COALESCE(NULLIF(cover, ''), ?) WHERE book_hash=?",
                (len(data["chapters"]), len(data["segments"]), language, cover, book_hash),
            )
            self._insert_segments(book_hash, data["segments"])

    def init_segments(self, book_hash: str, segments: List[dict]) -> None:
        """
        登记全书段落清单。已存在的行不覆盖（从而保留上次翻译进度）。

        :param segments: [{"index": int, "chapter_index": int, "text": str}, ...]
        """
        with self._lock, self._conn:
            self._insert_segments(book_hash, segments)

    def _insert_segments(self, book_hash, segments):
        self._progress_cache = None
        stamp = _now()
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO segments
                (book_hash, seg_index, chapter_index, source, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                (book_hash, s["index"], s.get("chapter_index", 0), s["text"],
                 STATUS_PENDING, stamp)
                for s in segments
            ),
        )

    def get_segments(self, book_hash: str) -> List[dict]:
        """返回全书段落（按 seg_index 升序）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM segments WHERE book_hash = ? ORDER BY seg_index ASC",
                (book_hash,),
            ).fetchall()
        return [dict(r) for r in rows]

    def chapter_sources(self, book_hash: str, chapter: int) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT seg_index, source, status FROM segments "
                "WHERE book_hash=? AND chapter_index=? ORDER BY seg_index",
                (book_hash, chapter),
            )]

    def locate(self, book_hash: str, needle: str):
        """导入时按文档顺序保存的原文，分批扫描，保留 Unicode 与空白匹配规则。"""
        last = -1
        while True:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT seg_index, chapter_index, source FROM segments "
                    "WHERE book_hash=? AND seg_index>? ORDER BY seg_index LIMIT 256",
                    (book_hash, last),
                ).fetchall()
            for last, chapter, source in rows:
                text = " ".join((source or "").split())
                if needle in text.lower():
                    return {"chapter_index": chapter, "seg_index": last, "text": text[:300]}
            if len(rows) < 256:
                return None

    def translation_sources(self, book_hash: str) -> List[dict]:
        """全文任务仅需序号、原文和状态，不复制已有译文或时间戳。"""
        with self._lock:
            return [dict(row) for row in self._conn.execute(
                "SELECT seg_index, source, status FROM segments WHERE book_hash=? ORDER BY seg_index",
                (book_hash,),
            )]

    def get_chapter_translations(self, book_hash: str, chapter_index: int) -> Dict[int, str]:
        """返回某一章节里已完成段落的 {seg_index: 译文}（供前端切换中文）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT seg_index, translated FROM segments "
                "WHERE book_hash = ? AND chapter_index = ? AND status = ?",
                (book_hash, chapter_index, STATUS_DONE),
            ).fetchall()
        return {r["seg_index"]: (r["translated"] or "") for r in rows}

    def save_results_bulk(self, book_hash: str, results: List[dict]) -> None:
        """
        批量保存翻译结果（一次事务，减少磁盘写入）。

        :param results: [{"index": int, "translated": str, "status": str}, ...]
        """
        if not results:
            return
        with self._lock, self._conn:
            self._progress_cache = None
            stamp = _now()
            self._conn.executemany(
                """
                UPDATE segments
                   SET translated = ?, status = ?, updated_at = ?
                 WHERE book_hash = ? AND seg_index = ?
                """,
                (
                    (r.get("translated", ""), r.get("status", STATUS_DONE), stamp,
                     book_hash, r["index"])
                    for r in results
                ),
            )

    def stats(self, book_hash: str) -> dict:
        """统计翻译进度 {total, done, failed, pending}。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS c FROM segments WHERE book_hash = ? GROUP BY status",
                (book_hash,),
            ).fetchall()
        result = {STATUS_DONE: 0, STATUS_FAILED: 0, STATUS_PENDING: 0}
        for r in rows:
            result[r["status"]] = r["c"]
        result["total"] = sum(result.values())
        return result

    # ==================================================================
    # ③ 元数据（术语表 / 摘要）
    # ==================================================================
    def set_meta(self, book_hash: str, key: str, value) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO meta (book_hash, key, value) "
                "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM books WHERE book_hash=?)",
                (book_hash, key, json.dumps(value, ensure_ascii=False), book_hash),
            )
            self._conn.commit()

    def get_meta(self, book_hash: str, key: str, default=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE book_hash = ? AND key = ?",
                (book_hash, key),
            ).fetchone()
        if not row or row["value"] is None:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    def set_glossary(self, book_hash: str, glossary: dict) -> None:
        self.set_meta(book_hash, "glossary", glossary)

    def get_glossary(self, book_hash: str) -> Optional[dict]:
        return self.get_meta(book_hash, "glossary", default=None)

    def set_summary(self, book_hash: str, summary: str) -> None:
        self.set_meta(book_hash, "summary", summary)

    def get_summary(self, book_hash: str) -> str:
        return self.get_meta(book_hash, "summary", default="") or ""

    # ==================================================================
    # ④ 点词/句翻译缓存
    # ==================================================================
    def get_phrase(self, text_hash: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT translated FROM phrase_cache WHERE text_hash = ?", (text_hash,)
            ).fetchone()
        return row["translated"] if row else None

    def set_phrase(self, text_hash: str, source: str, translated: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO phrase_cache (text_hash, source, translated, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (text_hash, source, translated, _now()),
            )
            self._conn.commit()

    # ==================================================================
    # ⑪ 图片翻译缓存
    # ==================================================================
    def get_image_translation(self, image_key: str):
        """命中返回 items 列表（空列表 = 这张图没文字）；没缓存过返回 None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT items FROM image_translations WHERE image_key = ?",
                (image_key,),
            ).fetchone()
        if not row:
            return None
        try:
            items = json.loads(row["items"] or "[]")
        except Exception:
            return None
        return items if isinstance(items, list) else None

    def set_image_translation(self, image_key: str, items: list) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO image_translations "
                "(image_key, items, updated_at) VALUES (?, ?, ?)",
                (image_key, json.dumps(items, ensure_ascii=False), _now()),
            )
            self._conn.commit()

    # ==================================================================
    # ⑥ 词典查词记录
    # ==================================================================
    def add_dict_history(
        self,
        word: str,
        book_hash: str = None,
        chapter_index: int = None,
        seg_index: int = None,
    ) -> None:
        """
        记一次查词。同一个词只留一条（不分大小写），重复查会刷新时间、排到最前面，
        所以这张表天然就是"最近查过的词"列表，不会越滚越长。

        book_hash = 这一次是在哪本书里查的（词典面板按书分格显示）。
        同一个词换一本书再查，记录会跟到新书那边（仍然只有一条，不会越滚越长）。

        chapter_index / seg_index = 这次是在哪一章、哪一段查的。
        词典面板里点这个词时，阅读器据此跳回原文里的那句话（老记录没有位置，前端会按词搜索）。
        """
        word = (word or "").strip()
        if not word:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO dict_history "
                "(word, looked_at, book_hash, chapter_index, seg_index) "
                "VALUES (?, ?, ?, ?, ?)",
                (word, _now(), book_hash or None, chapter_index, seg_index),
            )
            self._conn.commit()

    def list_dict_history(self, limit: int = 200, engine: str = "") -> List[dict]:
        """
        返回查词记录，最近查的排前面。

        每条都带上当时查到的词条内容（音标 / 词性 / 释义 / 例句）——
        词条正文本来就在 phrase_cache 里，这里按同样的键取回来拼上，
        **不重复存一份**，所以词典面板能直接显示完整词条。

        还会带上 book_hash / book_title（连表查 books），前端据此按书分格显示；
        书被删了或老记录没记到书名时 book_title 为 None，前端归到「（未分类）」。

        万一某个词的缓存被清掉了，entry 为 None，前端只显示单词本身。
        """
        with self._lock:
            rows = self._conn.execute(
                # looked_at 只精确到秒，同一秒内查的多个词用 rowid 兜底排序
                # （REPLACE 会删旧行插新行，所以 rowid 越大 = 越新）
                "SELECT h.word, h.looked_at, h.book_hash, h.chapter_index, h.seg_index, "
                "b.title AS book_title "
                "FROM dict_history h LEFT JOIN books b ON b.book_hash = h.book_hash "
                "ORDER BY h.looked_at DESC, h.rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            if not rows:
                return []

            # 一次把用到的缓存都捞出来（marks 只是问号占位，不会有注入）
            # 老库没有引擎标签。优先读取当前引擎，回退到原来的无标签缓存。
            keys = [dictionary_key(r["word"]) for r in rows]
            if engine:
                keys.extend(dictionary_key(r["word"], engine) for r in rows)
            marks = ",".join("?" * len(keys))
            entries: Dict[str, dict] = {}
            for c in self._conn.execute(
                f"SELECT text_hash, translated FROM phrase_cache WHERE text_hash IN ({marks})",
                keys,
            ):
                try:
                    entries[c["text_hash"]] = json.loads(c["translated"])
                except (TypeError, json.JSONDecodeError):
                    pass

        return [
            {"word": r["word"], "looked_at": r["looked_at"],
             "book_hash": r["book_hash"], "book_title": r["book_title"],
             "chapter_index": r["chapter_index"], "seg_index": r["seg_index"],
             "entry": (entries.get(dictionary_key(r["word"], engine))
                       or entries.get(dictionary_key(r["word"])))}
            for r in rows
        ]

    def clear_dict_history(self) -> None:
        """清空查词记录（只清记录，词典缓存不动，已查过的词再查也不花钱）。"""
        with self._lock:
            for row in self._conn.execute("SELECT word FROM dict_history").fetchall():
                self._add_tombstone("dict", (row["word"] or "").lower())
            self._conn.execute("DELETE FROM dict_history")
            self._conn.commit()

    def delete_dict_history(self, word: str) -> int:
        """删掉一个词的查词记录（大小写不敏感）；返回实际删除条数。

        只删 dict_history 这条记录，**不删 phrase_cache 里的词条缓存** ——
        以后再看同一个词仍然秒出、不花钱。
        """
        word = (word or "").strip()
        if not word:
            return 0
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM dict_history WHERE word = ? COLLATE NOCASE", (word,)
            )
            if cur.rowcount:
                self._add_tombstone("dict", word.lower())
            self._conn.commit()
            return int(cur.rowcount or 0)

    # ==================================================================
    # ⑤ 书签 / 笔记 / 划线
    # ==================================================================
    def add_annotation(
        self,
        book_hash: str,
        chapter_index: int,
        seg_index: Optional[int],
        anno_type: str,
        text: str = "",
        note: str = "",
        char_start: Optional[int] = None,
        char_end: Optional[int] = None,
    ) -> int:
        """新增一条标注，返回其 id。"""
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO annotations
                    (uid, book_hash, chapter_index, seg_index, type, text, note,
                     char_start, char_end, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, book_hash, chapter_index, seg_index, anno_type,
                 text, note, char_start, char_end, _now()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_annotations(self, book_hash: str, anno_type: Optional[str] = None) -> List[dict]:
        """列出某本书的标注（可按类型过滤）。"""
        with self._lock:
            if anno_type:
                rows = self._conn.execute(
                    "SELECT * FROM annotations WHERE book_hash = ? AND type = ? "
                    "ORDER BY chapter_index ASC, id ASC",
                    (book_hash, anno_type),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM annotations WHERE book_hash = ? "
                    "ORDER BY chapter_index ASC, id ASC",
                    (book_hash,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_highlights(self, book_hash: str, chapter_index: int) -> List[dict]:
        """
        返回某章的划线列表，供前端精确高亮。

        每一项形如 {"seg_index": 12, "start": 3, "end": 9}：
        表示第 12 段原文里第 3~9 个字符需要加底色。
        start/end 为空时（旧数据）表示整段划线。
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT seg_index, char_start, char_end FROM annotations "
                "WHERE book_hash = ? AND chapter_index = ? AND type = ? AND seg_index IS NOT NULL",
                (book_hash, chapter_index, ANNO_HIGHLIGHT),
            ).fetchall()
        return [
            {"seg_index": r["seg_index"], "start": r["char_start"], "end": r["char_end"]}
            for r in rows
        ]

    def counts_by_book(self) -> Dict[str, Dict[str, int]]:
        """
        按书统计各类标注的数量，供书架页显示（例如"划线 12 · 笔记 3"）。

        :return: {book_hash: {"highlight": n, "note": n, ...}}
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT book_hash, type, COUNT(*) AS c FROM annotations "
                "GROUP BY book_hash, type"
            ).fetchall()
        result: Dict[str, Dict[str, int]] = {}
        for r in rows:
            result.setdefault(r["book_hash"], {})[r["type"]] = r["c"]
        return result

    def delete_annotation(self, anno_id: int) -> None:
        with self._lock:
            row = self._conn.execute(
                "SELECT uid FROM annotations WHERE id = ?", (anno_id,)
            ).fetchone()
            self._conn.execute("DELETE FROM annotations WHERE id = ?", (anno_id,))
            if row and row["uid"]:
                self._add_tombstone("annotation", row["uid"])
            self._conn.commit()

    # ==================================================================
    # ⑥ 阅读进度 / 全局偏好（云端同步的数据来源）
    # ==================================================================
    def _upsert(self, table: str, keys: dict, values: dict) -> None:
        """
        可移植的 upsert：先 UPDATE，没命中再 INSERT。

        为什么不用 `ON CONFLICT ... DO UPDATE`：安卓 7（minSdk 24）自带
        SQLite 3.9，不支持这个语法（3.24+ 才有），用了会直接抛语法错。
        """
        where = " AND ".join(f"{k} = ?" for k in keys)
        cur = self._conn.execute(
            f"UPDATE {table} SET " + ", ".join(f"{k} = ?" for k in values) +
            f" WHERE {where}",
            list(values.values()) + list(keys.values()),
        )
        if cur.rowcount == 0:
            cols = list(keys) + list(values)
            placeholders = ", ".join("?" for _ in cols)
            self._conn.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                list(keys.values()) + list(values.values()),
            )

    def set_progress(
        self,
        book_hash: str,
        chapter_index: int,
        seg_index: Optional[int] = None,
        percent: float = 0.0,
    ) -> None:
        """记下这本书读到哪（章号 + 段锚点 + 章内比例）。"""
        with self._lock:
            self._upsert(
                "reading_progress",
                {"book_hash": book_hash},
                {
                    "chapter_index": int(chapter_index or 0),
                    "seg_index": seg_index,
                    "percent": float(percent or 0),
                    "updated_at": _now(),
                },
            )
            self._conn.commit()

    def get_progress(self, book_hash: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reading_progress WHERE book_hash = ?", (book_hash,)
            ).fetchone()
        return dict(row) if row else None

    def list_progress(self) -> Dict[str, dict]:
        """{book_hash: 进度}，书架一次取全，避免逐本查询。"""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM reading_progress").fetchall()
        return {r["book_hash"]: dict(r) for r in rows}

    def set_app_kv(self, key: str, value) -> None:
        """存一个全局偏好（主题 / 字号 / 行距…），value 会被 JSON 序列化。"""
        with self._lock:
            self._upsert(
                "app_kv",
                {"key": key},
                {"value": json.dumps(value, ensure_ascii=False), "updated_at": _now()},
            )
            self._conn.commit()

    def get_app_kv(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM app_kv WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return default

    def list_app_kv(self) -> Dict[str, object]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value, updated_at FROM app_kv").fetchall()
        out = {}
        for r in rows:
            try:
                out[r["key"]] = {"value": json.loads(r["value"]), "updated_at": r["updated_at"]}
            except (ValueError, TypeError):
                continue
        return out

    # ==================================================================
    # ⑦ 同步支撑：导出本地全量 / 记账 / 落盘云端数据
    # ==================================================================
    def _add_tombstone(self, kind: str, key: str) -> None:
        """记一条删除墓碑（调用方自己负责 commit）。"""
        self._conn.execute(
            "INSERT OR REPLACE INTO sync_tombstone (kind, key, deleted_at) VALUES (?, ?, ?)",
            (kind, key, _now()),
        )

    def sync_source(self) -> List[dict]:
        """
        把本地需要同步的数据摊平成一条条记录。

        返回 [{kind, key, payload, updated_at}]。
        云端表 yidu_records 就是按 (user_id, kind, key) 存的，这边一一对应。
        """
        out: List[dict] = []
        with self._lock:
            for r in self._conn.execute("SELECT * FROM books").fetchall():
                out.append({
                    "kind": "book",
                    "key": r["book_hash"],
                    "payload": {
                        "title": r["title"],
                        "author": r["author"],
                        "chapter_count": r["chapter_count"],
                        "seg_count": r["seg_count"],
                        "language": r["language"],
                        "added_at": r["added_at"],
                        # 各设备各读了多少秒：合并规则是"按设备取较大值"，见 merge_read_times
                        "read_times": self.read_times_by_device(r["book_hash"]),
                    },
                    "updated_at": r["added_at"] or _now(),
                })
            for r in self._conn.execute("SELECT * FROM reading_progress").fetchall():
                out.append({
                    "kind": "progress",
                    "key": r["book_hash"],
                    "payload": {
                        "chapter_index": r["chapter_index"],
                        "seg_index": r["seg_index"],
                        "percent": r["percent"],
                    },
                    "updated_at": r["updated_at"] or _now(),
                })
            for r in self._conn.execute(
                "SELECT * FROM annotations WHERE uid IS NOT NULL"
            ).fetchall():
                out.append({
                    "kind": "annotation",
                    "key": r["uid"],
                    "payload": {
                        "book_hash": r["book_hash"],
                        "chapter_index": r["chapter_index"],
                        "seg_index": r["seg_index"],
                        "type": r["type"],
                        "text": r["text"],
                        "note": r["note"],
                        "char_start": r["char_start"],
                        "char_end": r["char_end"],
                        "created_at": r["created_at"],
                    },
                    "updated_at": r["created_at"] or _now(),
                })
            for r in self._conn.execute("SELECT * FROM dict_history").fetchall():
                out.append({
                    "kind": "dict",
                    "key": (r["word"] or "").lower(),
                    "payload": {
                        "word": r["word"],
                        "looked_at": r["looked_at"],
                        "book_hash": r["book_hash"],
                        "chapter_index": r["chapter_index"],
                        "seg_index": r["seg_index"],
                    },
                    "updated_at": r["looked_at"] or _now(),
                })
            for r in self._conn.execute("SELECT * FROM app_kv").fetchall():
                # device_id 是本机的身份，绝不能同步 ——
                # 一旦同步出去，两台的设备会共用一个 id，阅读时长就串账了。
                if r["key"] == "device_id":
                    continue
                try:
                    value = json.loads(r["value"])
                except (ValueError, TypeError):
                    continue
                out.append({
                    "kind": "setting",
                    "key": r["key"],
                    "payload": {"value": value},
                    "updated_at": r["updated_at"] or _now(),
                })
        return out

    def tombstones(self) -> List[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sync_tombstone").fetchall()
        return [
            {
                "kind": r["kind"],
                "key": r["key"],
                "payload": {},
                "updated_at": r["deleted_at"] or _now(),
            }
            for r in rows
        ]

    def sync_meta_map(self) -> Dict[tuple, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sync_meta").fetchall()
        return {(r["kind"], r["key"]): dict(r) for r in rows}

    def set_sync_meta(self, kind: str, key: str, remote_at: str, local_hash: str) -> None:
        with self._lock:
            self._upsert(
                "sync_meta",
                {"kind": kind, "key": key},
                {"remote_at": remote_at, "local_hash": local_hash},
            )
            self._conn.commit()

    def clear_tombstone(self, kind: str, key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM sync_tombstone WHERE kind = ? AND key = ?", (kind, key)
            )
            self._conn.commit()

    def apply_remote(self, kind: str, key: str, payload: dict) -> None:
        """
        把云端一条记录写进本地（云端更新时调用）。
        只做"存在即更新 / 不存在即插入"，冲突判断在 cloud.py 里做。
        """
        payload = payload or {}
        with self._lock:
            if kind == "book":
                # 封面文件名只在本机有效（图片不参与同步），
                # 所以更新时**不能**带上 cover，否则会把本地已有的封面清空。
                exists = self._conn.execute(
                    "SELECT 1 FROM books WHERE book_hash = ?", (key,)
                ).fetchone()
                fields = {
                    "title": payload.get("title"),
                    "author": payload.get("author"),
                    "chapter_count": payload.get("chapter_count"),
                    "seg_count": payload.get("seg_count"),
                    "language": payload.get("language"),
                    "added_at": payload.get("added_at") or _now(),
                }
                if not exists:
                    fields["cover"] = None
                self._upsert("books", {"book_hash": key}, fields)
                # 阅读时长：把云端各设备的账本并进来，再重算总分
                self.merge_read_times(key, payload.get("read_times") or {})
            elif kind == "progress":
                self._upsert(
                    "reading_progress",
                    {"book_hash": key},
                    {
                        "chapter_index": payload.get("chapter_index") or 0,
                        "seg_index": payload.get("seg_index"),
                        "percent": payload.get("percent") or 0.0,
                        "updated_at": payload.get("updated_at") or _now(),
                    },
                )
            elif kind == "annotation":
                self._upsert(
                    "annotations",
                    {"uid": key},
                    {
                        "book_hash": payload.get("book_hash"),
                        "chapter_index": payload.get("chapter_index") or 0,
                        "seg_index": payload.get("seg_index"),
                        "type": payload.get("type") or ANNO_NOTE,
                        "text": payload.get("text") or "",
                        "note": payload.get("note") or "",
                        "char_start": payload.get("char_start"),
                        "char_end": payload.get("char_end"),
                        "created_at": payload.get("created_at") or _now(),
                    },
                )
            elif kind == "dict":
                word = payload.get("word") or key
                # 查词记录只认"最近一次查"的时间，其它字段保留本地的
                self._upsert(
                    "dict_history",
                    {"word": word},
                    {
                        "looked_at": payload.get("looked_at") or _now(),
                        "book_hash": payload.get("book_hash"),
                        "chapter_index": payload.get("chapter_index"),
                        "seg_index": payload.get("seg_index"),
                    },
                )
            elif kind == "setting":
                # 防御：早期版本可能把 device_id 当设置传上去了，
                # 这里拒收，免得两台设备共用一个设备 id 把阅读时长记混。
                if key == "device_id":
                    return
                self._upsert(
                    "app_kv",
                    {"key": key},
                    {
                        "value": json.dumps(payload.get("value"), ensure_ascii=False),
                        "updated_at": _now(),
                    },
                )
            self._conn.commit()

    def apply_remote_delete(self, kind: str, key: str) -> None:
        """云端已删除 → 本地也跟着删（不写墓碑，避免来回弹）。"""
        with self._lock:
            if kind == "book":
                self._progress_cache = None
                for table in ("books", "segments", "meta", "annotations", "read_time_dev",
                              "reading_progress"):
                    self._conn.execute(
                        f"DELETE FROM {table} WHERE book_hash = ?", (key,)
                    )
            elif kind == "progress":
                self._conn.execute(
                    "DELETE FROM reading_progress WHERE book_hash = ?", (key,)
                )
            elif kind == "annotation":
                self._conn.execute("DELETE FROM annotations WHERE uid = ?", (key,))
            elif kind == "dict":
                self._conn.execute(
                    "DELETE FROM dict_history WHERE word = ? COLLATE NOCASE", (key,)
                )
            elif kind == "setting":
                self._conn.execute("DELETE FROM app_kv WHERE key = ?", (key,))
            self._conn.execute(
                "DELETE FROM sync_meta WHERE kind = ? AND key = ?", (kind, key)
            )
            self._conn.commit()