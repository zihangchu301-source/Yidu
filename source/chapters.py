"""已导入的章节只需读文件，不必加载 EPUB 解析器。"""
import os
from typing import Optional


def get_chapter_html(book_dir: str, chapter_index: int) -> Optional[str]:
    """
    读取某章已保存的 HTML（导入时由 server 落盘为 ch_<index>.html）。
    """
    path = os.path.join(book_dir, f"ch_{chapter_index}.html")
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return f.read()
