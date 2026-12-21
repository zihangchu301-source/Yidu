# -*- coding: utf-8 -*-
"""
fix_exam_layout.py —— 给「试卷类」EPUB / 已导入书籍补上语义化版式
================================================================
适用对象：四六级真题这类“整份卷子都是扁平 <p>”的电子书。原始排版里
    「1. A) ...」和 B/C/D 全是同一种段落，Directions、Section、Part 也没有层级，
    在阅读器里就是一大片没区别的字，做精读很累。

本脚本**只做两件事**：
    1. 给每个段落加语义 class（exam-part / exam-section / exam-directions /
       exam-qgroup / exam-stem / exam-opt / exam-para / exam-stmt / exam-bank-row …）
    2. 把「一道题干 + 它的 B/C/D 选项」用一个 <div class="exam-q"> 包起来

**绝不改动任何文字内容**，也绝不碰 <span class="seg" data-i="N">。
这是硬约束：
    * data-i 是译文、划线的定位锚点，动了就等于所有翻译和划线全废；
    * 划线的 char_start / char_end 是相对 seg 内文字算的，文字一变就错位。

两种用法：
    python tools/fix_exam_layout.py --book c7770ed8   # 修已导入的书（static/books/<hash>/ch_*.html）
    python tools/fix_exam_layout.py --epub X.epub     # 修 EPUB 里的章节（以后重新导入也好看）

同一个文件重复跑是安全的（已经有 exam-* class 就跳过）。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import zipfile
from typing import List, Optional

from bs4 import BeautifulSoup

# 与 static/style.css 里「考试卷版面」一节配套。
EXAM_CLASSES = (
    "exam-part", "exam-section", "exam-meta", "exam-meta-line", "exam-directions",
    "exam-qgroup", "exam-q", "exam-stem", "exam-opt", "exam-passage",
    "exam-passage-title", "exam-para", "exam-text", "exam-statements",
    "exam-stmt", "exam-bank", "exam-bank-row", "exam-zh-prompt",
)

# ---- 各类行的判定规则（都在“去掉首尾空白后”的纯文本上匹配） ----
RE_PART = re.compile(r"^Part\s+[IVX]+\b")
RE_SECTION = re.compile(r"^Section\s+[A-C]\s*$")
RE_PASSAGE = re.compile(r"^Passage\s+(One|Two|Three|Four|Five)\s*$")
RE_DIRECTIONS = re.compile(r"^Directions\s*[:：]")
RE_QGROUP = re.compile(r"^Questions?\s+\d+\s*(to|~|–|-)\s*\d+")
# 「1. A) xxx」：题号和 A 选项挤在同一行（原 EPUB 的通病）
RE_Q_WITH_A = re.compile(r"^\d+\s*[.、]\s*[A-D]\s*[)）]")
RE_OPTION = re.compile(r"^[A-D]\s*[)）]\s")
# Section B 里段落是 A) B) C) … 一直排到 M)
RE_PARA_LETTER = re.compile(r"^[A-M]\s*[)）]\s")
RE_NUMBERED = re.compile(r"^\d+\s*[.、]\s*\S")
# 单词库一行：A) anywhere<TAB>I) exemption
RE_BANK = re.compile(r"^[A-O]\s*[)）].*\t.*[A-O]\s*[)）]")
# 词库最后一行常常只有一个词、没有第二列（如「H) entails」），紧跟在上面的词库之后
RE_BANK_TAIL = re.compile(r"^[A-O]\s*[)）]\s*[A-Za-z][A-Za-z'\-]{0,18}\s*$")


def is_blank(el) -> bool:
    return not el.get_text(strip=True)


def block_text(el) -> str:
    """取段落纯文本。**不传 separator**，这样单词库行里的制表符能原样留下。"""
    return el.get_text()


def has_exam_class(el) -> bool:
    classes = el.get("class") or []
    return any(c in EXAM_CLASSES for c in classes)


def looks_like_passage_title(text: str, next_text: str) -> bool:
    """
    Section B 的语篇标题：它自己没有任何前缀，紧跟其后的段落以「A) 」开头。
    用这个特征把它标成标题，免得标题和正文一样大。
    """
    if not text or len(text) > 200:
        return False
    return bool(RE_PARA_LETTER.match(next_text or ""))


def classify(text: str, ctx: dict, next_text: str) -> str:
    """给一段文字判类型，返回类型名（不是 class 名）。"""
    t = text.strip()
    if not t:
        return "skip"

    # ① 卷首信息区（在线收听提示、网址、套数说明）：出现在第一个 Part 之前
    if not ctx["seen_part"]:
        if t.startswith("▶") or "http://" in t or "https://" in t:
            return "meta"
        if re.match(r"^六级\s*·", t) or re.match(r"^CET[- ]?6", t, re.I):
            return "meta"

    # ② 大标题层级
    if RE_PART.match(t):
        return "part"
    if RE_SECTION.match(t):
        return "section"
    if RE_PASSAGE.match(t):
        return "passage_title"
    if RE_DIRECTIONS.match(t):
        return "directions"
    if RE_QGROUP.match(t):
        return "qgroup"

    # ③ 单词库（带制表符，两列）——必须排在选项判断之前
    if "\t" in t and RE_BANK.match(t):
        return "bank_row"
    # 词库的最后一行（单个词、没有第二列）：紧跟在别的词库行后面，替它补进框里
    if ctx.get("in_bank") and RE_BANK_TAIL.match(t):
        return "bank_row"

    # ④ 题目
    if RE_Q_WITH_A.match(t):
        return "q_stem"          # 题号 + A 选项同一行
    if RE_NUMBERED.match(t):
        # Section C 的题干（46. What …）或 Section B 的陈述句（36. …）
        return "q_stem" if ctx["section"] != "B" else "statement"

    # ⑤ 字母开头：Section B 的段落，或 A)/B)/C)/D) 选项
    if RE_PARA_LETTER.match(t):
        # 已经在做题（上一行是题干）→ 这里一定是选项，没有例外。
        # 否则 Section B 的正文段落也是字母开头，只能靠上下文区分。
        if ctx["in_question"]:
            return "option"
        if ctx["section"] == "B" and looks_like_passage_title(t, next_text):
            return "passage_title"
        return "para"

    # ⑥ 其余 = 正文
    if ctx["section"] == "B" and not ctx["in_question"] and looks_like_passage_title(t, next_text):
        return "passage_title"
    return "text"


def transform_fragment(html: str) -> str:
    """
    把一份章节 HTML（可能是 <body>…</body> 片段，也可能是整份 XHTML）重排。
    只加 class / 包一层 div，文字与 span.seg 一律原样保留。
    """
    has_body = "<body" in html
    soup = BeautifulSoup(html, "html.parser")
    root = soup.body if (has_body and soup.body) else soup

    blocks = [el for el in root.find_all(recursive=False)
              if getattr(el, "name", None) in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "div")]
    if not blocks:
        return html
    if any(has_exam_class(el) for el in blocks):
        return html  # 已经处理过，直接跳过（幂等）

    texts = [block_text(el) for el in blocks]

    ctx = {"seen_part": False, "section": None, "in_question": False,
           "in_statements": False, "in_bank": False}
    kinds: List[str] = []
    for i, el in enumerate(blocks):
        nxt = texts[i + 1] if i + 1 < len(texts) else ""
        kind = classify(texts[i], ctx, nxt)
        kinds.append(kind)
        # 更新上下文（顺序很重要：先判类型，再改状态）
        t = texts[i].strip()
        ctx["in_bank"] = kind == "bank_row"
        if kind == "part":
            ctx["seen_part"] = True
            ctx["section"] = None
            ctx["in_question"] = False
            ctx["in_statements"] = False
        elif kind == "section":
            m = RE_SECTION.match(t)
            ctx["section"] = m.group(0).split()[-1] if m else None
            ctx["in_question"] = False
            ctx["in_statements"] = False
        elif kind in ("q_stem", "statement"):
            ctx["in_question"] = True
            ctx["in_statements"] = kind == "statement"
        elif kind in ("para", "text", "passage_title"):
            # 遇到新的正文块，当前题目组结束
            ctx["in_question"] = False
            ctx["in_statements"] = False

    # ---- 重建结构：按类型包容器 ----
    # 先把旧块全部从根节点上摘下来（保留引用）。不这么做的话，后面把 el append 进
    # 新容器之后，再统一 extract 就会把它们从容器里又摘走 —— 内容会整块丢掉。
    for el in blocks:
        el.extract()

    new_nodes = []
    open_q = None          # 正在收集的题目组（dict: div, options_done）
    open_bank = None       # 正在收集的单词库
    open_stmts = None      # 正在收集的陈述句组
    open_meta = None       # 卷首信息区
    open_passage = None    # 语篇容器

    def close_all():
        nonlocal open_q, open_bank, open_stmts, open_meta, open_passage
        open_q = open_bank = open_stmts = open_meta = open_passage = None

    for el, kind in zip(blocks, kinds):
        if kind == "skip":
            continue

        if kind == "meta":
            if open_meta is None:
                close_all()
                open_meta = soup.new_tag("div")
                open_meta["class"] = ["exam-meta"]
                new_nodes.append(open_meta)
            el["class"] = ["exam-meta-line"]
            open_meta.append(el)
            continue

        if kind == "part":
            close_all()
            el.name = "h2"
            el["class"] = ["exam-part"]
            new_nodes.append(el)
            continue

        if kind == "section":
            close_all()
            el.name = "h3"
            el["class"] = ["exam-section"]
            new_nodes.append(el)
            continue

        if kind == "passage_title":
            if open_passage is None:
                open_q = open_bank = open_stmts = open_meta = None
                open_passage = soup.new_tag("div")
                open_passage["class"] = ["exam-passage"]
                new_nodes.append(open_passage)
            el.name = "h3"
            el["class"] = ["exam-passage-title"]
            open_passage.append(el)
            open_q = None
            continue

        if kind == "directions":
            close_all()
            el["class"] = ["exam-directions"]
            new_nodes.append(el)
            continue

        if kind == "qgroup":
            close_all()
            el["class"] = ["exam-qgroup"]
            new_nodes.append(el)
            continue

        if kind == "bank_row":
            if open_bank is None:
                close_all()
                open_bank = soup.new_tag("div")
                open_bank["class"] = ["exam-bank"]
                new_nodes.append(open_bank)
            el["class"] = ["exam-bank-row"]
            open_bank.append(el)
            continue

        if kind == "q_stem":
            open_bank = open_stmts = open_meta = None
            open_q = soup.new_tag("div")
            open_q["class"] = ["exam-q"]
            new_nodes.append(open_q)
            el["class"] = ["exam-stem"]
            open_q.append(el)
            continue

        if kind == "option":
            el["class"] = ["exam-opt"]
            if open_q is not None:
                open_q.append(el)
            else:
                new_nodes.append(el)
            continue

        if kind == "statement":
            if open_stmts is None:
                open_q = open_bank = open_meta = open_passage = None
                open_stmts = soup.new_tag("div")
                open_stmts["class"] = ["exam-statements"]
                new_nodes.append(open_stmts)
            el["class"] = ["exam-stmt"]
            open_stmts.append(el)
            continue

        if kind == "para":
            el["class"] = ["exam-para"]
            if open_passage is not None:
                open_passage.append(el)
            else:
                if open_q is not None:
                    open_q = None
                new_nodes.append(el)
            continue

        # kind == "text"
        el["class"] = ["exam-text"]
        if open_passage is not None:
            open_passage.append(el)
        else:
            open_q = None
            new_nodes.append(el)

    # ---- 把组装好的新结构挂回根节点 ----
    for node in new_nodes:
        root.append(node)

    # ---- 标记「选词填空」的正文段落（.exam-cloze）----
    # 判断依据很实在：紧挨在词库（.exam-bank）前面、同一 Section 里的一串正文段落。
    # 前端 renderSegText 只对 .exam-cloze 里的段落把 26–35 的题号画成填空横线。
    for bank in root.select(".exam-bank"):
        prev = bank.previous_sibling
        while prev is not None:
            name = getattr(prev, "name", None)
            if name in ("h1", "h2", "h3"):      # 到了上一级标题就停
                break
            classes = prev.get("class") if hasattr(prev, "get") else None
            if classes and "exam-text" in classes and "exam-cloze" not in classes:
                prev["class"] = list(classes) + ["exam-cloze"]
            prev = prev.previous_sibling

    return str(soup)


def fix_book_dir(book_dir: str) -> List[str]:
    """修一本已导入书的 ch_*.html，返回改过的文件名。"""
    changed = []
    for name in sorted(os.listdir(book_dir)):
        if not re.match(r"ch_\d+\.html$", name):
            continue
        path = os.path.join(book_dir, name)
        with open(path, "r", encoding="utf-8") as f:
            old = f.read()
        new = transform_fragment(old)
        if new != old:
            shutil.copy2(path, path + ".bak")
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            changed.append(name)
    return changed


def fix_epub(path: str) -> List[str]:
    """修 EPUB 里的 xhtml/html 章节，返回改过的条目名。"""
    changed = []
    tmp = path + ".tmp"
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if re.search(r"\.(xhtml|html|htm)$", item.filename, re.I):
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
                if text is not None and "<p" in text:
                    new = transform_fragment(text)
                    if new != text:
                        changed.append(item.filename)
                        data = new.encode("utf-8")
            zout.writestr(item, data)
    if changed:
        shutil.copy2(path, path + ".bak")
        os.replace(tmp, path)
    else:
        os.remove(tmp)
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description="给试卷类 EPUB 补语义化版式")
    ap.add_argument("--book", help="已导入书籍的 book_hash（前缀也认）")
    ap.add_argument("--epub", help="EPUB 文件路径")
    ap.add_argument("--root", default=r"D:\EPUBReader", help="运行目录（默认 D:\\EPUBReader）")
    args = ap.parse_args()

    if not args.book and not args.epub:
        ap.print_help()
        return 2

    if args.book:
        books_root = os.path.join(args.root, "static", "books")
        cands = [d for d in os.listdir(books_root) if d.startswith(args.book)]
        if len(cands) != 1:
            print(f"找不到唯一的书：{args.book} → {cands}")
            return 1
        book_dir = os.path.join(books_root, cands[0])
        changed = fix_book_dir(book_dir)
        print(f"{cands[0][:12]} 改动：{changed or '无（已处理过）'}")

    if args.epub:
        changed = fix_epub(args.epub)
        print(f"{os.path.basename(args.epub)} 改动条目：{changed or '无'}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
