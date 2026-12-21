"""投进来的一堆文件怎么分：谁是当前，其余都当资料。

扁平规则（2026-11-02）：没有格式强弱、没有"课本/资料"身份。
还没当前时，按拖入顺序取第一份够格的；已经有当前，拖入只加资料。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pptx import Presentation

from digital_human import intake


def _make_deck(path: Path, text: str = "第 1 页") -> Path:
    """造一份真的能读的 pptx：能不能当当前，看解析出来的字，不看文件名。"""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(0, 0, 300, 120).text_frame.text = text
    prs.save(path)
    return path


@pytest.fixture
def desktop(tmp_path: Path) -> Path:
    """桌面上放着两份课件、一份讲义和一份 pdf。"""
    _make_deck(tmp_path / "7.2.pptx", "7.2 的内容")
    _make_deck(tmp_path / "7.3.pptx", "7.3 的内容")
    (tmp_path / "教案.md").write_text("讲义", encoding="utf-8")
    (tmp_path / "丙讲义.pdf").write_bytes(b"x")     # 只当“已有当前”，decide 不探它
    return tmp_path


def _names(paths: tuple[str, ...]) -> list[str]:
    return [Path(item).name for item in paths]


def test_the_first_file_becomes_the_current_when_nothing_is_open(
    desktop: Path,
) -> None:
    """没有当前时按拖入顺序取第一份：老师先拖谁，谁就是当前。

    2026-11-02 拍板：不按格式排队。先拖教案、后拖课件，当前就是教案；
    想讲课件，点课件那枚标签即可。
    """
    verdict = intake.decide(
        [str(desktop / "教案.md"), str(desktop / "7.2.pptx")], None
    )
    assert Path(verdict.main or "").name == "教案.md"
    assert _names(verdict.docs) == ["7.2.pptx"]
    assert _names(verdict.files) == ["教案.md", "7.2.pptx"]


def test_an_existing_current_is_kept_when_more_files_arrive(desktop: Path) -> None:
    """已经有当前：再拖课件也只当资料，不弹"要不要换"、不替老师换。"""
    current = str(desktop / "7.2.pptx")
    verdict = intake.decide(
        [str(desktop / "7.3.pptx"), str(desktop / "教案.md")], current
    )
    assert verdict.main == current
    assert _names(verdict.docs) == ["7.3.pptx", "教案.md"]
    assert verdict.notes == ()


def test_dropping_only_material_keeps_the_current(desktop: Path) -> None:
    """只递讲义：当前不动，全部当资料，不啰嗦。"""
    current = str(desktop / "7.2.pptx")
    verdict = intake.decide([str(desktop / "教案.md")], current)
    assert verdict.main == current
    assert _names(verdict.docs) == ["教案.md"]


def test_dropping_the_same_file_again_is_not_a_question(desktop: Path) -> None:
    """老师把正在用的那份又拖了一次：什么都不用问，也不重复进资料。"""
    current = str(desktop / "7.2.pptx")
    verdict = intake.decide([current], current)
    assert verdict.main == current
    assert verdict.docs == ()


def test_rejected_files_keep_their_own_message(desktop: Path, tmp_path: Path) -> None:
    """收不下的要当场说人话；能收的那份照常进清单。"""
    (tmp_path / "老课件.ppt").write_bytes(b"x")
    verdict = intake.decide([str(tmp_path / "老课件.ppt"), str(desktop / "7.2.pptx")], None)
    assert _names(verdict.files) == ["7.2.pptx"]
    assert any("另存成 pptx" in message for message in verdict.rejects)


def test_nothing_usable_gives_nothing_but_a_reason(tmp_path: Path) -> None:
    (tmp_path / "工具.zip").write_bytes(b"x")
    verdict = intake.decide([str(tmp_path / "工具.zip")], None)
    assert verdict.files == () and verdict.main is None
    assert verdict.rejects == ("工具.zip：这个我用不了",)


# ---------- 体量不再是身份：大书也能当当前 ----------


def _huge_book(folder: Path, name: str = "丁-大书.md") -> Path:
    """真造一本二十万字的书：体量只影响漏斗怎么读，不影响它能不能当当前。"""
    path = folder / name
    path.write_text("# 大书\n\n" + "这是书里的正文。" * 30000, encoding="utf-8")
    return path


def test_a_huge_book_can_be_the_current(tmp_path: Path) -> None:
    """只拖一本二十万字的书：它就是当前；整份读不完交给漏斗摘录。"""
    book = _huge_book(tmp_path)
    verdict = intake.decide([str(book)], None)

    assert verdict.main == str(book)
    assert verdict.docs == ()
    assert verdict.notes == ()


def test_the_first_file_wins_even_if_the_second_is_a_deck(tmp_path: Path) -> None:
    """同一批里有大书也有课件：第一份（大书）就是当前；点标签可换。"""
    book = _huge_book(tmp_path)
    deck = _make_deck(tmp_path / "7.2.pptx", "7.2")

    verdict = intake.decide([str(book), str(deck)], None)

    assert verdict.main == str(book)
    assert verdict.docs == (str(deck),)
    assert verdict.notes == ()


def test_a_huge_book_with_an_existing_current_just_stays_material(
    tmp_path: Path,
) -> None:
    """已经有当前：大书直接当资料，当前不动。"""
    deck = _make_deck(tmp_path / "7.2.pptx", "7.2")
    book = _huge_book(tmp_path)

    verdict = intake.decide([str(book)], str(deck))

    assert verdict.main == str(deck)
    assert verdict.docs == (str(book),)
    assert verdict.notes == ()


def test_a_scanned_pdf_can_be_the_current_file(tmp_path: Path, monkeypatch) -> None:
    """扫描版只是没文字层，不是坏文件：必须能当当前，后续按页读图。"""
    pdf = tmp_path / "扫描教材.pdf"
    pdf.write_bytes(b"fake-pdf")
    from digital_human.lesson import Probe

    monkeypatch.setattr(intake.materials, "probe", lambda path: Probe(pages=12, scanned=True))
    monkeypatch.setattr(intake, "probe", lambda path: Probe(pages=12, scanned=True))

    verdict = intake.decide([str(pdf)], None)

    assert verdict.main == str(pdf.resolve())
    assert verdict.files == (str(pdf.resolve()),)


def test_broken_file_never_becomes_the_current(tmp_path: Path) -> None:
    """打不开的不当当前（它不是"身份"问题，是根本没内容可读）。"""
    broken = tmp_path / "坏课件.pptx"
    broken.write_text("not a zip", encoding="utf-8")

    verdict = intake.decide([str(broken)], None)

    assert verdict.main is None
    assert verdict.files == (str(broken.resolve()),)
    assert verdict.notes and "打不开" in verdict.notes[0]


def test_an_empty_file_never_becomes_the_current(tmp_path: Path) -> None:
    empty = tmp_path / "空.md"
    empty.write_bytes(b"")

    verdict = intake.decide([str(empty)], None)

    assert verdict.files == ()
    assert verdict.main is None
    assert verdict.rejects == ("《空》是空文件，先不用了",)
