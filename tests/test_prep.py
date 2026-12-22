from __future__ import annotations

from pathlib import Path

import pytest
from pptx import Presentation

from digital_human import config, prep
from digital_human.lesson import load_lesson
from digital_human.prep import PrepError, prepare

SUPPLEMENT = """# 常见错误

## 把极限和函数值混为一谈

学生常以为 f(a) 必须等于极限值。其实函数在 a 处可以没有定义：
f(x)=(x²-1)/(x-1) 在 x=1 处没定义，但极限是 2。
"""


def _make_pptx(path: Path, pages: int, *, blank: bool = False) -> Path:
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for number in range(1, pages + 1):
        slide = prs.slides.add_slide(layout)
        if blank:
            continue
        slide.shapes.title.text = f"第 {number} 页"
        slide.placeholders[1].text = f"第 {number} 页的正文内容"
    prs.save(str(path))
    return path


@pytest.fixture
def lesson_folder(tmp_path: Path) -> Path:
    """老师那一摊：一份课件 + 一份小资料，都在临时目录里。"""
    folder = tmp_path / "函数的极限"
    folder.mkdir()
    _make_pptx(folder / "函数的极限.pptx", pages=3)
    (folder / "常见错误提醒.md").write_text(SUPPLEMENT, encoding="utf-8")
    return folder


def test_prep_note_keeps_warnings_so_the_card_can_show_them(
    lesson_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """课件读图失败的那几页要跟着笔记走：卡片提示、备课笔记里都看得见。"""
    from digital_human.lesson import Lesson

    real = load_lesson(lesson_folder)
    fake = Lesson(
        lesson_id=real.lesson_id,
        title=real.title,
        root=real.root,
        pdf_path=real.pdf_path,
        mode=real.mode,
        slides=real.slides,
        chunks=real.chunks,
        sources=real.sources,
        warnings=["第 2 页图片没读出，重开课件再备一次"],
    )
    monkeypatch.setattr(prep, "load_lesson", lambda *args, **kwargs: fake)

    note = prepare(lesson_folder)

    assert note.warnings == ["第 2 页图片没读出，重开课件再备一次"]


def test_page_note_is_the_funnel_output_not_a_second_search() -> None:
    """笔记不再自己捞一遍：它只拼装漏斗给这一页的最终选段 + 老师备注。

    2026-11-01 拍板合成一套——两套选段规则并排跑，笔记和上下文迟早对不上。
    """
    from digital_human.lesson import SlideRecord

    slide = SlideRecord(index=3, title="", text="", notes="这里做个实验")
    note = prep._page_note(slide, [("教参.md", "这一刻表盘读数为零。")])

    assert note == "老师备注：这里做个实验\n[教参.md] 这一刻表盘读数为零。"


def test_prepare_links_supplement_to_the_page_it_explains(lesson_folder: Path) -> None:
    """大资料（L2 走检索）里的例子要挂到讲同一件事的那一页上，而不是平均摊。

    小资料（L1）整份在上下文里，不再挂页（那是重复）——它进 full_texts 名单。
    """
    # 关键句放前面：笔记每页只留 600 字，埋在尾巴上会被截掉
    body = "极限值的错误一。" * 40 + "".join(
        f"第{index}段是无关内容。" for index in range(5000)
    )
    (lesson_folder / "常见错误提醒.md").write_text(body, encoding="utf-8")

    note = prepare(lesson_folder)

    # L2 的段落挂在最相关的那页上（fixture 三页里第 1 页讲错误一）
    assert "错误一" in note.page_note(1)
    assert "常见错误提醒.md" in note.page_note(1)


def test_a_small_supplement_lands_in_the_full_texts_list(lesson_folder: Path) -> None:
    """小资料（L1）整份进上下文，不挂页——但要让老师看得见它被读了。"""
    note = prepare(lesson_folder)

    assert "常见错误提醒.md" in note.full_texts
    assert note.page_note(1) == ""      # 没备注、没 L2 摘录：这页笔记就是空的


def test_prepare_reports_progress_per_material(lesson_folder: Path) -> None:
    """进度按文件份数报（重活在漏斗里按份跑）：课件也算一份。"""
    seen: list[tuple[int, int]] = []
    prepare(lesson_folder, progress=lambda done, total: seen.append((done, total)))
    assert seen == [(1, 2), (2, 2)]


def test_prepare_writes_nothing_to_disk(lesson_folder: Path) -> None:
    """备完课，老师的文件夹和软件自己的 data 都不该多出任何一本账（D13/D20）。

    笔记是这批文件的派生物：存成文件迟早和桌面这一摊对不上——老师移走一份，
    磁盘上那本还写着它。反向验证：把 `prep._write` 接回来，这条立刻红。
    """
    from digital_human.config import data_dir

    before = {path.name for path in lesson_folder.iterdir()}

    note = prepare(lesson_folder)

    assert note.page_count == 3
    assert {path.name for path in lesson_folder.iterdir()} == before, "老师文件夹被写了东西"
    home = data_dir()
    assert not (home / "courses").exists(), "课号账本目录又长回来了"
    assert not list(home.rglob("prep.json")), "页笔记还在落盘"
    assert not list(home.rglob("备课笔记.md")), "给老师看的笔记还在落盘"


def test_prepare_refuses_a_lesson_without_any_text(tmp_path: Path) -> None:
    """扫描版 PDF / 纯图片课件：说清楚读不到字，而不是备出一份空笔记。"""
    folder = tmp_path / "扫描件"
    folder.mkdir()
    _make_pptx(folder / "扫描件.pptx", pages=2, blank=True)
    with pytest.raises(PrepError, match="没找到能读的文字"):
        prepare(folder)


def test_prepare_hands_the_running_settings_to_the_reader(
    lesson_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """备课也要把设置递下去：图片识别、看图模型位都在那份设置里。

    不传就落回出厂默认（没 Key、不扫图），老师勾了「识别课件图片」也白搭。
    """
    from digital_human.config import Settings

    real = load_lesson(lesson_folder)
    seen: dict[str, object] = {}

    def fake_load(*args, **kwargs):
        seen.update(kwargs)
        return real

    monkeypatch.setattr(prep, "load_lesson", fake_load)
    running = Settings(mock=True, image_scan=True)
    prepare(lesson_folder, settings=running)

    assert seen["settings"] is running


def test_prepare_ignores_another_deck_in_the_same_folder(lesson_folder: Path) -> None:
    """老师备的是 A、放的是 B：B 拿不到 A 的笔记，宁可当没备课。

    认回来这件事归 `Session.note_for`（见 tests/test_session.py），这里只保证
    笔记上写的 `main_file` 是 A——指针对了，别处才不会认错。
    """
    note = prepare(lesson_folder)
    assert Path(note.main_file).name == "函数的极限.pptx"


def test_prepare_does_not_eat_its_own_note_on_the_second_run(lesson_folder: Path) -> None:
    """`备课笔记\\` 里的 md 不能被当成补充资料读进来，否则越备越乱。"""
    first = prepare(lesson_folder)
    second = prepare(lesson_folder)
    assert second.supplement_count == first.supplement_count == 1
    assert [item["name"] for item in load_lesson(lesson_folder).sources] == [
        "函数的极限.pptx",
        "常见错误提醒.md",
    ]


def test_prepare_honours_the_deck_the_teacher_picked(tmp_path: Path) -> None:
    """文件夹里两版课件时，以老师亲手点的那一份为准。"""
    folder = tmp_path / "两版"
    folder.mkdir()
    _make_pptx(folder / "旧版.pptx", pages=9)
    picked = _make_pptx(folder / "新版.pptx", pages=2)
    note = prepare(picked)
    assert Path(note.main_file).name == "新版.pptx"
    assert note.page_count == 2


def test_prepare_accepts_a_deck_without_any_supplement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只拖了主讲件也要能备课：老师最常见的动作就是把这一课的课件拖进去。

    早先这种情况 pages 为空，一律报"资料里没找到能读的文字"，
    课件明明有字也备不了课（真机 2026-10-27 06:42 连报两次）。
    """
    folder = tmp_path / "只有课件"
    folder.mkdir()
    deck = _make_pptx(folder / "只有课件.pptx", pages=2)
    logs: list[str] = []
    monkeypatch.setattr(prep, "log", logs.append)

    note = prepare(deck, files=[deck])

    assert note.page_count == 2
    assert note.supplement_count == 0
    assert note.pages == {}
    assert any("只挂了主讲件" in line for line in logs), (
        "补充资料为 0 时日志该按 supplement_count 报「只挂了主讲件」"
    )


def test_prep_log_distinguishes_supplements_from_deck_only(
    lesson_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """带了补充资料时，日志不能仍按「没有补充资料」那条分支记（确保判据是份数不是别的）。"""
    logs: list[str] = []
    monkeypatch.setattr(prep, "log", logs.append)

    prepare(lesson_folder)

    assert any("资料 1 份" in line for line in logs)
    assert not any("只挂了主讲件" in line for line in logs)


def test_broken_deck_says_so_instead_of_raising_the_raw_error(tmp_path: Path) -> None:
    """没拷全的 pptx（不是压缩包）要变成一句人话，别把解析库的异常甩到界面上。"""
    broken = tmp_path / "坏掉的课件.pptx"
    broken.write_text("not a zip", encoding="utf-8")

    with pytest.raises(prep.PrepError) as caught:
        prepare(broken, files=[broken])

    assert "打不开" in str(caught.value)


# ---------- 取消：半成品什么都不留 ----------


def test_cancel_midway_leaves_no_note_behind(lesson_folder: Path) -> None:
    r"""老师点了取消：读过的几页全丢，这一摊一个字都不记（更不落盘）。"""
    state = {"cancel": False}

    def progress(_done: int, _total: int) -> None:
        state["cancel"] = True          # 读完第一页老师就点了取消

    with pytest.raises(prep.PrepCancelled):
        prepare(lesson_folder, progress=progress, cancelled=lambda: state["cancel"])

    assert {path.name for path in lesson_folder.iterdir()} == {
        "函数的极限.pptx", "常见错误提醒.md"}
    assert not list(config.data_dir().rglob("prep.json")), "半成品写成了笔记"


def test_prepare_works_without_a_deck(tmp_path: Path) -> None:
    """老师明确不要课本（`no_deck`）：没有页码也得能备、能问。"""
    book = tmp_path / "丁-大书.md"
    book.write_text("# 大书\n\n" + "这是书里的正文。" * 30000, encoding="utf-8")

    note = prepare(tmp_path, no_deck=True)

    assert note.page_count == 0
    assert note.pages == {}
    assert note.supplement_count == 1
    assert "没有页码可跟" in note.headline()
    assert note.title == tmp_path.name
    # 没有课本就是没有：绝不能拿文件夹（或书）冒充主讲件
    assert note.main_file == ""
    assert not list(config.data_dir().rglob("prep.json")), "笔记不该落盘（D13）"


def test_removing_the_deck_leaves_the_materials_working(tmp_path: Path) -> None:
    """先把课件删掉、只剩资料：不能因此备不了课，也不能把资料一起丢掉。

    这是老师课上真会做的事——讲完课件把 pptx 挪走，只留教案和书。
    """
    deck = _make_pptx(tmp_path / "7.2.pptx", pages=3)
    book = tmp_path / "书.md"
    book.write_text("# 第一章\n\n" + "这是书里的正文。" * 30000, encoding="utf-8")

    first = prepare(tmp_path, files=[str(deck), str(book)])
    assert first.page_count == 3

    deck.unlink()
    again = prepare(tmp_path, files=[str(book)], no_deck=True)

    assert again.page_count == 0
    assert again.supplement_count == 1
    assert "没有页码可跟" in again.headline()


# ---------- 笔记自己记着有没有真页码（2026-12-21 审核 P2-1） ----------


def test_a_markdown_note_says_sections_not_pages(tmp_path: Path) -> None:
    """md / docx / html 的「第 N 页」是切出来的块：笔记自己记着，`headline()` 默认就说「节」。

    备课框那条 `prep` 事件消息是 `note.headline()` 不带参数调用的——默认值必须来自
    笔记自己，否则 docx 备完还在说「《教案》 12 页」（审核 P2-1）。
    """
    book = tmp_path / "教案.md"
    book.write_text("# 第一章\n\n正文一。\n\n# 第二章\n\n正文二。\n", encoding="utf-8")

    note = prepare(book)

    assert note.page_count > 0, "这份确实切出了块"
    assert note.real_pages is False
    assert "节（没有真页码）" in note.headline()
    assert "页" not in note.headline().replace("页码", "")


def test_a_pptx_note_still_says_pages(tmp_path: Path) -> None:
    """真页码的课件照旧说「页」。"""
    deck = _make_pptx(tmp_path / "7.2.pptx", pages=3)

    note = prepare(tmp_path, files=[str(deck)])

    assert note.real_pages is True
    assert "3 页" in note.headline()
    assert "节" not in note.headline()


def test_headline_can_still_be_told_otherwise() -> None:
    """调用方明确指定时以指定的为准（挂的是另一份时用）。"""
    from digital_human.prep import PrepNote

    note = PrepNote(folder="", title="教案", main_file="", page_count=12,
                    supplement_count=1, pages={}, real_pages=False)
    assert "节（没有真页码）" in note.headline()
    assert "12 页" in note.headline(real_pages=True)
