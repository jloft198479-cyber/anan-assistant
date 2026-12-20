"""拖进来的一批路径怎么变成"能用的文件"：收谁、拒谁、护栏。

清单本身不在这里——它只活一份，在 `session.Session`（见 `test_session.py`）。
`materials.py` 已经从"记账本"退成纯过滤器：不落盘、不认路径、不跨运行。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pptx import Presentation

from digital_human import lesson as lesson_module
from digital_human import materials
from digital_human.materials import expand
from digital_human.prep import prepare


def _make_pptx(path: Path, pages: int = 2) -> Path:
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for number in range(1, pages + 1):
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = f"第 {number} 页"
        slide.placeholders[1].text = f"第 {number} 页的正文"
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return path


@pytest.fixture
def dirty_desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """模拟老师桌面：一堆别的课件 + 备课笔记，外加要用的那一课。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    desktop = tmp_path / "桌面"
    desktop.mkdir()
    for number in range(1, 8):
        _make_pptx(desktop / f"别的课{number}.pptx", pages=1)
    (desktop / "笔记.draft").write_text("x", encoding="utf-8")
    return desktop


def test_expand_keeps_only_the_dropped_file(dirty_desktop: Path) -> None:
    """拖一份进框，只收这一份，不把同桌的七八课一起收走。"""
    picked = _make_pptx(dirty_desktop / "7.2.pptx", pages=2)
    assert expand([picked]) == [picked.resolve()]


def test_expand_walks_folder_and_skips_junk(dirty_desktop: Path) -> None:
    """拖文件夹时才递归；临时文件、不认识的格式、备课笔记都不进清单。"""
    folder = dirty_desktop / "这一课"
    _make_pptx(folder / "7.2.pptx", pages=2)
    (folder / "教案.md").write_text("# 教案\n", encoding="utf-8")
    (folder / "~$7.2.pptx").write_text("", encoding="utf-8")
    (folder / "谁.exe").write_bytes(b"x")
    (folder / "备课笔记").mkdir()
    (folder / "备课笔记" / "备课笔记.md").write_text("# 旧笔记\n", encoding="utf-8")

    names = sorted(p.name for p in expand([folder]))
    assert names == ["7.2.pptx", "教案.md"]


def test_prepare_reads_only_dropped_files(dirty_desktop: Path) -> None:
    """核心修复：桌面一堆课件时，按清单备课只读清单里的，不吃隔壁的课。"""
    main = _make_pptx(dirty_desktop / "7.2.pptx", pages=2)
    note = dirty_desktop / "7.2 教案.md"
    note.write_text("# 教案\n\n第 1 页的正文：极限的定义。\n第 1 页的正文再讲一遍。\n", encoding="utf-8")

    prep_note = prepare(main, files=[main, note])

    assert prep_note.main_file == str(main.resolve())
    assert prep_note.page_count == 2
    names = [item["name"] for item in prep_note.sources]
    assert names == ["7.2.pptx", "7.2 教案.md"]


def test_prepare_without_files_still_scans_folder(dirty_desktop: Path) -> None:
    """旧路径不变：不传清单时还是按“选文件夹=整包读”走。"""
    main = _make_pptx(dirty_desktop / "7.2.pptx", pages=2)
    prep_note = prepare(dirty_desktop)
    assert prep_note.page_count == 2
    assert len(prep_note.sources) > 2  # 同目录其他课件仍被当成资料
    assert main.exists()


# ---------- 格式口径：只收 pptx / pdf / md，拒收的必须说人话 ----------


def test_drop_says_why_each_unsupported_file_is_rejected(tmp_path: Path) -> None:
    """拖错格式时老师要当场知道为什么，不能等备课才报错、更不能静默消失。

    docx 从 2026-10-31 起能读了（教案多半是它），所以它不再出现在拒收里。
    """
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    for name in ("老课件.ppt", "老教案.doc", "工具.zip"):
        (tmp_path / name).write_bytes(b"x")

    found, messages = materials.scan([
        str(tmp_path / "老课件.ppt"),
        str(deck),
        str(tmp_path / "老教案.doc"),
        str(tmp_path / "工具.zip"),
    ])

    assert [path.name for path in found] == ["7.2.pptx"]
    assert messages == [
        "老课件.ppt：老格式的 ppt 我打不开，另存成 pptx 再拖给我",
        "老教案.doc：老格式的 doc 我打不开，另存成 docx 或 PDF 再拖给我",
        "工具.zip：这个我用不了",
    ]


def test_folder_with_nothing_readable_says_so(tmp_path: Path) -> None:
    """整包拖进来却一份都读不了：不能一声不吭。"""
    folder = tmp_path / "第三单元"
    folder.mkdir()
    (folder / "老教案.doc").write_bytes(b"x")
    (folder / "练习.zip").write_bytes(b"x")

    found, messages = materials.scan([str(folder)])

    assert found == []
    assert messages == [materials.EMPTY_FOLDER]


def test_temporary_and_hidden_files_do_not_produce_scolding(tmp_path: Path) -> None:
    """Word 的 ~$ 临时件和隐藏文件不是老师拖错了，别拿它报错。"""
    temp = tmp_path / "~$教案.docx"
    temp.write_bytes(b"x")
    hidden = tmp_path / ".说明.md"
    hidden.write_text("x", encoding="utf-8")

    found, messages = materials.scan([str(temp), str(hidden)])

    assert found == []
    assert messages == []


# ---------- 拖入时的两个护栏 ----------


def test_a_whole_desktop_is_capped_instead_of_swallowed(tmp_path: Path, monkeypatch) -> None:
    """误拖整个桌面：先收够上限，把"还有多少没进"说清楚，不整批拒绝。"""
    monkeypatch.setattr(materials, "FOLDER_LIMIT", 5)
    for index in range(9):
        (tmp_path / f"课{index}.md").write_text("# 一\n\n内容\n", encoding="utf-8")

    found, messages = materials.scan([tmp_path])

    assert len(found) == 5
    assert any("我只收了前 5 份" in message for message in messages)


def test_a_picture_only_pdf_never_enters_the_funnel(tmp_path: Path) -> None:
    """扫描版 pdf：头部几页全是图就当场说一句，不占额度也不装懂。"""
    pytest.importorskip("pypdfium2")
    pdf = tmp_path / "扫描件.pdf"
    _write_pages(pdf, [""] * 6)          # 6 页，一个字都没有

    found, messages = materials.scan([pdf])

    assert found == []
    assert any("扫描版" in message for message in messages)


def test_a_text_pdf_is_kept(tmp_path: Path) -> None:
    """有字层的 pdf 照收：闸门不能把正常书也拦下来。"""
    pytest.importorskip("pypdfium2")
    pdf = tmp_path / "教参.pdf"
    _write_pages(pdf, ["Shared vision of a good collective"] * 6)

    found, messages = materials.scan([pdf])

    assert found == [pdf.resolve()]
    assert messages == []


def test_a_broken_pdf_is_refused_with_a_human_reason(tmp_path: Path) -> None:
    """没拷全、加密的 pdf：当场说一句，别安静收下再在备课时报“没找到字”。"""
    broken = tmp_path / "丁.pdf"
    broken.write_bytes(b"not a pdf")

    found, messages = materials.scan([broken])

    assert found == []
    assert messages == ["《丁》打不开，可能加密或损坏，先不用了"]


def test_an_empty_file_is_refused_before_it_reaches_the_list(tmp_path: Path) -> None:
    empty = tmp_path / "空教案.md"
    empty.write_bytes(b"")

    found, messages = materials.scan([empty])

    assert found == []
    assert messages == ["《空教案》是空文件，先不用了"]


def test_a_folder_itself_never_enters_the_list(tmp_path: Path) -> None:
    """文件夹曾经被当成过"课本"：过滤器只出文件，目录一条都不许混进来。"""
    lesson = tmp_path / "这一课"
    lesson.mkdir()
    book = lesson / "书.md"
    book.write_text("内容", encoding="utf-8")

    found = expand([lesson, book])

    assert [path.name for path in found] == ["书.md"]
    assert all(path.is_file() for path in found)


def _write_pages(path: Path, pages: list[str]) -> None:
    """手写一个最小 pdf：不引依赖，只验"有没有字"。"""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    content_ids = [
        add(
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode()
        )
        for stream in (
            f"BT /F1 24 Tf 50 700 Td ({text}) Tj ET" for text in pages
        )
    ]
    pages_id = len(objects) + len(pages) + 1
    page_ids = [
        add(
            b"<</Type/Page/Parent %d 0 R/MediaBox[0 0 595 842]/Contents %d 0 R"
            b"/Resources<</Font<</F1 %d 0 R>>>>>>" % (pages_id, content, font)
        )
        for content in content_ids
    ]
    kids = b" ".join(b"%d 0 R" % pid for pid in page_ids)
    assert add(b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, len(pages))) == pages_id
    catalog = add(b"<</Type/Catalog/Pages %d 0 R>>" % pages_id)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<</Size %d/Root %d 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, catalog, xref,
    )
    path.write_bytes(bytes(out))
