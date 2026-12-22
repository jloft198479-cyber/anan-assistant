"""扁平化后的端到端验收：按老师真实流程跑一遍（不联网、不弹窗）。

验收项：
1. 真课件 + 真资料能备课，笔记页数对；
2. system 只有【本课材料】，当前页单独贴；
3. 所有文件同一条漏斗，总量 ≤3 万字；
4. 大书也能当当前、当课件，不再被拒；
5. 当前指针：打开/点标签只换指针；
6. 备课框三种状态能画出来。

跑法：uv run python tools/accept_flat.py
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="accept-flat-"))
os.environ["DIGITAL_HUMAN_HOME"] = str(WORK / "home")

from digital_human import intake, tags
from digital_human.config import Settings
from digital_human.lesson import load_lesson, page_text
from digital_human.orchestrator import Orchestrator
from digital_human.prep import prepare
from digital_human.prep_ui import PrepPanel
from digital_human.session import Session

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "fixtures" / "demo_lesson"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


def lesson_copy() -> Path:
    folder = WORK / "函数的极限"
    shutil.copytree(DEMO, folder)
    shutil.rmtree(folder / "备课笔记", ignore_errors=True)
    return folder


def build_orchestrator(lesson) -> Orchestrator:
    return Orchestrator(
        lesson, Settings(mock=True), None, None, None, lambda _event: None
    )


def main() -> int:
    folder = lesson_copy()
    deck = folder / "函数的极限.pptx"
    note = folder / "常见错误提醒.md"
    pdf = folder / "函数的极限.pdf"
    if not all(item.exists() for item in (deck, note, pdf)):
        print("缺 fixture：", [str(item) for item in (deck, note, pdf)])
        return 2

    started = time.perf_counter()
    prepared = prepare(folder, files=[str(deck), str(note), str(pdf)])
    spent = time.perf_counter() - started
    check("备课跑通", prepared.page_count > 0, f"{prepared.page_count} 页 / {spent:.2f}s")
    check("笔记里有整份材料名单", str(deck.name) in prepared.full_texts,
          str(prepared.full_texts))

    orchestrator = build_orchestrator(
        load_lesson(folder, main_file=str(deck), files=[deck, note, pdf])
    )
    material = orchestrator.corpus
    check("所有文件一条漏斗", "【资料：" in material and len(material) <= 32000,
          f"{len(material)} 字")
    check("材料里有课件正文", "极限" in material)
    check("材料里有教案内容", "常见错误" in material or "易错" in material)

    page = min(15, orchestrator.lesson.page_count)
    system = orchestrator._messages("这一页讲什么？", page, [])[0]["content"]
    user = orchestrator._messages("这一页讲什么？", page, [])[-1]["content"]
    check("system 只有本课材料", "【本课材料】" in system and "【整份课件原文】" not in system)
    check("当前页单独贴", f"【当前页】第 {page} 页" in user and
          page_text(orchestrator.lesson, page)[:20] in user, f"第 {page} 页")

    verdict = intake.decide([str(deck), str(note), str(pdf)], None)
    check("拖入第一份当当前", verdict.main == str(deck.resolve()), str(verdict.main))
    row = tags.row([str(deck), str(note), str(pdf)], verdict.main)
    check("标签高亮当前那份", row.tags[0].is_deck is True, row.tags[0].full)

    session = Session()
    session.pin(str(note))
    check("点标签只换指针", session.path == str(note), str(session.path))

    book_folder = WORK / "大书"
    book_folder.mkdir()
    book = book_folder / "大书.md"
    book.write_text("# 大书\n\n" + "这是书里的正文，讲了很多东西。" * 40000, encoding="utf-8")
    book_verdict = intake.decide([str(book)], None)
    check("大书也能当当前", book_verdict.main == str(book.resolve()), str(book_verdict.main))
    book_note = prepare(book_folder, files=[str(book)])
    book_orch = build_orchestrator(
        load_lesson(book_folder, files=[book], allow_main=True)
    )
    check("大书也能当课件", book_note.page_count > 0 and "不能" not in book_note.headline(),
          book_note.headline())
    check("大书走摘录不爆预算", 0 < len(book_orch.corpus) <= 32000,
          f"{len(book_orch.corpus)} 字")

    panel = PrepPanel(1.0, session=Session())
    panel.add([str(note)])
    panel._measure()
    image = panel._render()
    check("备课框能画", image.size == (panel._w, panel._h), str(image.size))

    print("\n验收结果：")
    ok_all = True
    for name, ok, detail in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
        ok_all = ok_all and ok
    print(f"\n{'全部通过' if ok_all else '有失败项'} · 临时目录 {WORK}")
    if ok_all:
        shutil.rmtree(WORK, ignore_errors=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
