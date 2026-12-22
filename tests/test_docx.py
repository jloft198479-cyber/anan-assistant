"""docx 当教案读：按标题切块、表格拍平、坏文件不炸。

夹具用 zipfile 手写一个**结构真实**的 docx（真的 `[Content_Types].xml` +
`word/document.xml`），不引 python-docx——生产代码也不依赖它，测的必须是同一条路。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

import digital_human.lesson as lesson_module
from digital_human import materials
from digital_human.lesson import _parse_docx, load_lesson

_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats'
    '-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)


def _p(text: str, heading: int = 0) -> str:
    style = (
        f'<w:pPr><w:pStyle w:val="Heading{heading}"/></w:pPr>' if heading else ""
    )
    return f'<w:p>{style}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _table(rows: list[list[str]]) -> str:
    body = "".join(
        "<w:tr>"
        + "".join(f"<w:tc>{_p(cell)}</w:tc>" for cell in row)
        + "</w:tr>"
        for row in rows
    )
    return f"<w:tbl>{body}</w:tbl>"


def _p_style(text: str, style: str) -> str:
    """按 style 原样套一个样式名：真实文件里这里是 Heading1 / 标题 1 / 1 都可能。"""
    return (
        f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
        f"<w:r><w:t>{text}</w:t></w:r></w:p>"
    )


def _write_docx(path: Path, body: str) -> Path:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_NS}"><w:body>{body}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("word/document.xml", document)
    return path


def test_docx_is_split_by_headings(tmp_path: Path) -> None:
    """一节一个块：老师问"第二环节讲了什么"要能对上，不能整份糊成一团。"""
    path = _write_docx(
        tmp_path / "相交线.docx",
        _p("相交线 教案", 1)
        + _p("认识对顶角")
        + _p("一、教学目标", 2)
        + _p("理解对顶角相等")
        + _p("二、教学环节", 2)
        + _p("先画图，再让学生找"),
    )

    slides = _parse_docx(path)

    assert [slide.title for slide in slides] == ["相交线 教案", "一、教学目标", "二、教学环节"]
    assert "认识对顶角" in slides[0].text
    assert "理解对顶角相等" in slides[1].text
    assert all(slide.kind == "docx" and slide.status == "ready" for slide in slides)


def test_docx_without_headings_is_chunked_by_length(tmp_path: Path) -> None:
    """整篇没有一个标题的教案：按长度切，别让五千字变成一个检索块。"""
    long_text = "分数这一节从平均分讲起。" * 200
    path = _write_docx(tmp_path / "教案.docx", _p(long_text))

    slides = _parse_docx(path)

    assert len(slides) > 1
    assert all(len(slide.text) <= 1000 for slide in slides)
    assert [slide.index for slide in slides] == list(range(1, len(slides) + 1))


def test_docx_table_is_flattened_into_lines(tmp_path: Path) -> None:
    """教案里的环节表要留着：一行一条，格与格之间用竖线隔开。"""
    path = _write_docx(
        tmp_path / "教案.docx",
        _p("教学环节", 1)
        + _table([["环节", "时间", "内容"], ["导入", "5 分", "复习"]])
        + _p("结束"),
    )

    slides = _parse_docx(path)

    assert "环节 | 时间 | 内容" in slides[0].text
    assert "导入 | 5 分 | 复习" in slides[0].text


def test_empty_docx_produces_no_slides(tmp_path: Path) -> None:
    """只有空段落的教案：不给假数据，返回空表由上层说人话。"""
    path = _write_docx(tmp_path / "空白.docx", _p("") + _p("   "))

    assert _parse_docx(path) == []


def test_wps_and_chinese_style_names_are_recognised(tmp_path: Path) -> None:
    """中文 Word/WPS 的标题样式常写成「标题 1」，老版本还会只写「1」。

    只认 Heading1 的话，老师家里的教案会整份变成一个块——照样能答，但答得糙。
    """
    path = _write_docx(
        tmp_path / "wps.docx",
        _p_style("第一环节", "标题 1")
        + _p("内容甲")
        + _p_style("第二环节", "1")
        + _p("内容乙")
        + _p_style("第三环节", "Heading2")
        + _p("内容丙"),
    )

    slides = _parse_docx(path)

    assert [slide.title for slide in slides] == ["第一环节", "第二环节", "第三环节"]


def test_revision_and_hyperlink_runs_are_kept(tmp_path: Path) -> None:
    """开着修订、插了超链接的教案：字不许丢（真实文件里 run 常被这两层包着）。"""
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        "<w:r><w:t>教学目标</w:t></w:r></w:p>"
        '<w:p><w:ins w:id="1" w:author="a"><w:r><w:t>新增的要求</w:t></w:r></w:ins>'
        '<w:hyperlink r:id="rId9" xmlns:r="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships"><w:r><w:t>链接文字</w:t></w:r></w:hyperlink></w:p>'
    )

    slides = _parse_docx(_write_docx(tmp_path / "修订.docx", body))

    assert "新增的要求" in slides[0].text
    assert "链接文字" in slides[0].text


def test_textbox_text_is_not_counted_twice(tmp_path: Path) -> None:
    """文本框里又是一个段落：那是图上的字，别和正文重复提取。"""
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        "<w:r><w:t>标题</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>正文</w:t></w:r><w:r><w:drawing><w:txbxContent>"
        "<w:p><w:r><w:t>框里的话</w:t></w:r></w:p>"
        "</w:txbxContent></w:drawing></w:r></w:p>"
    )

    slides = _parse_docx(_write_docx(tmp_path / "文本框.docx", body))

    assert "正文" in slides[0].text
    assert "框里的话" not in slides[0].text


def test_broken_docx_does_not_blow_up(tmp_path: Path) -> None:
    """拖进来一个改了后缀的假 docx：读不出字就算了，别让整堂课崩在异常上。"""
    fake = tmp_path / "假的.docx"
    fake.write_bytes(b"not a zip at all")

    assert _parse_docx(fake) == []


def test_docx_can_be_the_main_deck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """教案自己当主课件也能上下：单份 docx 走完整条 load_lesson。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    docx = _write_docx(
        tmp_path / "7.2 相交线.docx",
        _p("7.2 相交线", 1) + _p("两条直线相交成四个角") + _p("练习", 2) + _p("第 3 题讲对顶角"),
    )

    lesson = load_lesson(docx, use_cache=False)

    assert lesson.title.startswith("7.2 相交线")
    assert [slide.kind for slide in lesson.slides] == ["docx", "docx"]
    assert lesson.chunks                                   # 检索块建出来了
    assert lesson.sources[0]["type"] == "docx"             # 出处标对，卡片上不会写成 md


def test_docx_is_accepted_as_material(tmp_path: Path) -> None:
    """教案多半是 docx：拖进来要收，而且真能读出字。"""
    docx = _write_docx(tmp_path / "教案.docx", _p("教学目标", 1) + _p("会画对顶角"))

    found, messages = materials.scan([str(docx)])
    assert [path.name for path in found] == ["教案.docx"]
    assert messages == []


def test_old_doc_is_still_rejected_with_a_way_out(tmp_path: Path) -> None:
    """老 .doc 是二进制格式，不加库读不了：继续拒收，但要说清楚怎么办。"""
    old = tmp_path / "老教案.doc"
    old.write_bytes(b"x")

    found, messages = materials.scan([str(old)])

    assert found == []
    assert messages == ["老教案.doc：老格式的 doc 我打不开，另存成 docx 或 PDF 再拖给我"]


def test_paragraphs_inside_content_controls_are_kept(tmp_path: Path) -> None:
    """内容控件（w:sdt）包住的段落不能整段消失（审查问题 12）。

    Word 的封面页、日期拾取器、下拉列表都靠控件；四段里中间两段套在控件里，
    以前只剩第 1、4 段。
    """
    control = (
        "<w:sdt><w:sdtPr><w:alias w:val=\"封面\"/></w:sdtPr><w:sdtContent>"
        + _p("第二段在控件里")
        + _p("第三段也在控件里")
        + "</w:sdtContent></w:sdt>"
    )
    path = _write_docx(tmp_path / "控件.docx", _p("第一段") + control + _p("第四段"))

    text = lesson_module._docx_text(path)

    assert [line for line in text.splitlines()] == [
        "第一段", "第二段在控件里", "第三段也在控件里", "第四段",
    ]
