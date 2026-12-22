"""量两件事：把一本十几万字的书当「资料」拖进来要多久；同一节课第二次要多久。

给 `docs/资料一口进方案-2026-11-01.md` 的切片 1、2 当验收证据（它取代了 v0.1 附录 B）。
只量本地耗时，不调模型。

用法（在项目根目录跑）：
    .venv/Scripts/python.exe tools/bench_bigbook.py            # 15 万字 md
    .venv/Scripts/python.exe tools/bench_bigbook.py --pdf      # 200 页带文字层的 PDF
    .venv/Scripts/python.exe tools/bench_bigbook.py --pdf --pages 400 --slides 30

样本造在 `.tmp/bench-bigbook/`，跑完自动删，不进仓库。
数字会随机器和样本变——别把这里的输出当结论引用，重跑一遍。
"""

from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

WORK = ROOT / ".tmp" / "bench-bigbook"

SUBJECT = ["函数", "数列", "向量", "概率", "导数", "不等式", "立体几何", "解析几何"]
NOUN = ["极限", "连续性", "单调性", "极值", "公差", "通项", "投影", "相似", "分布"]
TAIL = [
    "这一步是整道题的关键，学生常在这里漏掉区间端点的讨论。",
    "先把条件整理成标准形式，再套用课本上的结论，不要一上来就硬算。",
    "注意与上一节的结论对照，两者的前提条件不同，不能直接搬用。",
    "这个结论在考试里出现频率很高，建议配合两道变式题一起练。",
]
PDF_LINE = (
    "Theorem 12.3 convergence of the bounded sequence on a closed interval "
    "follows from monotone convergence and the completeness axiom "
)


def _book_md(chars: int) -> str:
    random.seed(20261101)
    out = ["# 中学数学复习讲义\n"]
    got = 0
    chapter = 0
    while got < chars:
        chapter += 1
        out.append(f"\n## 第 {chapter} 章 {random.choice(NOUN)}的应用\n")
        for section in range(1, 9):
            body = [
                f"设 $a_n$ 为{random.choice(SUBJECT)}序列，我们来推导它的{random.choice(NOUN)}。"
                f"由定义可知，当 n 趋于无穷时，{random.choice(SUBJECT)}的{random.choice(NOUN)}"
                f"满足给定的条件。{random.choice(TAIL)}"
                for _ in range(3)
            ]
            block = (
                f"\n### {chapter}.{section} {random.choice(SUBJECT)}的{random.choice(NOUN)}\n\n"
                + "\n\n".join(body)
                + "\n"
            )
            out.append(block)
            got += len(block)
    return "".join(out)


def _book_pdf(path: Path, pages: int) -> None:
    """手写一份带文字层的 PDF：内置 Helvetica，没有字体文件也能提字。"""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font = add(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    content_ids = []
    for number in range(1, pages + 1):
        rows = ["BT /F1 9 Tf 40 800 Td 12 TL", f"(Chapter {number} - page {number}) Tj T*"]
        line = (PDF_LINE * 2)[:110].replace("(", "").replace(")", "")
        for _ in range(34):
            rows.append(f"({line}) Tj T*")
        rows.append("ET")
        stream = "\n".join(rows).encode()
        content_ids.append(add(b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream)))
    pages_id = len(objs) + pages + 1
    page_ids = [
        add(
            b"<</Type/Page/Parent %d 0 R/MediaBox[0 0 595 842]/Contents %d 0 R"
            b"/Resources<</Font<</F1 %d 0 R>>>>>>" % (pages_id, content, font)
        )
        for content in content_ids
    ]
    kids = b" ".join(b"%d 0 R" % pid for pid in page_ids)
    assert add(b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, pages)) == pages_id
    catalog = add(b"<</Type/Catalog/Pages %d 0 R>>" % pages_id)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<</Size %d/Root %d 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        catalog,
        xref,
    )
    path.write_bytes(bytes(out))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", action="store_true", help="造一份带文字层的 PDF 当书")
    parser.add_argument("--chars", type=int, default=150_000, help="md 样本的字数")
    parser.add_argument("--pages", type=int, default=200, help="pdf 样本的页数")
    parser.add_argument("--slides", type=int, default=20, help="主讲件页数")
    parser.add_argument("--keep", action="store_true", help="保留样本，方便自己打开看")
    args = parser.parse_args()

    if WORK.exists():
        shutil.rmtree(WORK)
    folder = WORK / "这一课"
    folder.mkdir(parents=True)
    os.environ["DIGITAL_HUMAN_HOME"] = str(WORK / "home")

    from pptx import Presentation

    from digital_human import funnel, prep as prepmod
    from digital_human.lesson import load_lesson

    random.seed(20261101)
    book_path = folder / ("教材.pdf" if args.pdf else "复习讲义.md")
    if args.pdf:
        _book_pdf(book_path, args.pages)
        label = f"{args.pages} 页 PDF / {book_path.stat().st_size / 1e6:.2f} MB"
    else:
        text = _book_md(args.chars)
        book_path.write_text(text, encoding="utf-8")
        label = f"{len(text)} 字 md"

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for number in range(1, args.slides + 1):
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = f"第 {number} 节 {random.choice(SUBJECT)}的{random.choice(NOUN)}"
        slide.placeholders[1].text = (
            f"本节讨论{random.choice(SUBJECT)}在给定区间上的{random.choice(NOUN)}。"
            f"{random.choice(TAIL)}"
        )
    prs.save(str(folder / "课件.pptx"))

    prepmod.data_dir = lambda: WORK / "home"
    print(f"[样本] 书：{label} / 课件 {args.slides} 页")

    started = time.perf_counter()
    lesson = load_lesson(folder, main_file=folder / "课件.pptx")
    print(f"[1] 解析整课 + 切块: {time.perf_counter() - started:.2f}s  切片={len(lesson.chunks)}")

    started = time.perf_counter()
    layout = funnel.build(lesson)
    first = time.perf_counter() - started
    print(f"[2] 漏斗第一次（逐份捞段落）: {first:.2f}s  进上下文={len(layout.text)}字")
    for tier in layout.tiers:
        print(f"    - {tier}")

    started = time.perf_counter()
    again = funnel.build(lesson)
    second = time.perf_counter() - started
    same = again.text == layout.text
    print(
        f"[3] 漏斗第二次（读 digest 缓存）: {second:.2f}s  "
        f"命中 {again.cached} 份  内容一致={same}"
    )

    shutil.rmtree(folder / "备课笔记", ignore_errors=True)
    started = time.perf_counter()
    note = prepmod.prepare(folder)
    print(f"[4] 备课（{note.page_count} 页逐页挂笔记）: {time.perf_counter() - started:.2f}s")

    if not args.keep:
        shutil.rmtree(WORK, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
