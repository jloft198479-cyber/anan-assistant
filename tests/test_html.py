"""网页文件（.html / .htm）进漏斗：能收、能读、能切、编码不乱。

背景：解析器随「资料一口进」一直在（lesson._html_text），2026-11-09 才把
准入名单打开。老中文网页常是 GBK 编码，是这里最容易翻车的点。
"""

from __future__ import annotations

from pathlib import Path

from digital_human import materials
from digital_human.lesson import load_lesson, parse_document, probe


def _write(path: Path, html: str, encoding: str) -> Path:
    path.write_text(html, encoding=encoding)
    return path


_UTF8_PAGE = (
    "<html><head><title>细胞</title>"
    "<style>body { color: red }</style></head>"
    "<body><h1>细胞的结构</h1>"
    "<p>细胞壁起保护作用。</p>"
    "<script>alert(1)</script>"
    "<table><tr><td>细胞膜</td><td>控制物质进出</td></tr></table>"
    "</body></html>"
)


def test_html_keeps_only_visible_words(tmp_path: Path) -> None:
    """脚本、样式、头部全扔；人看得见的字全留，块级标签处断行。"""
    path = _write(tmp_path / "细胞.html", _UTF8_PAGE, "utf-8")

    slides = parse_document(path)
    text = "\n".join(slide.text for slide in slides)

    assert "细胞壁起保护作用。" in text
    assert "细胞膜" in text
    assert "控制物质进出" in text
    assert "alert" not in text
    assert "color: red" not in text


def test_html_slices_into_pages_like_markdown(tmp_path: Path) -> None:
    """网页没有页概念，按标题/长度切片，和 md 走同一条漏斗。"""
    path = _write(tmp_path / "细胞.html", _UTF8_PAGE, "utf-8")

    slides = parse_document(path)

    assert slides
    assert all(slide.text for slide in slides)


def test_declared_gbk_page_decodes_right(tmp_path: Path) -> None:
    """页面 meta 自报 GBK：按自报的读，不能按 utf-8 硬读出乱码。"""
    path = _write(
        tmp_path / "老网页.html",
        '<html><head><meta charset="gb2312"></head><body><p>细胞膜控制物质进出</p></body></html>',
        "gbk",
    )

    slides = parse_document(path)

    assert "细胞膜控制物质进出" in "\n".join(s.text for s in slides)


def test_gbk_page_without_meta_falls_back(tmp_path: Path) -> None:
    """没自报编码的老页面：utf-8 解不动就退 gb18030，不能再吐乱码。"""
    path = _write(
        tmp_path / "没编码.html",
        "<html><body><p>光合作用制造有机物</p></body></html>",
        "gbk",
    )

    slides = parse_document(path)

    assert "光合作用制造有机物" in "\n".join(s.text for s in slides)


def test_broken_html_still_yields_words(tmp_path: Path) -> None:
    """截断的脏页面：不抛异常，能救多少字救多少。"""
    path = _write(
        tmp_path / "烂页.html",
        "<html><body><h1>细胞核是控制中心</h1><p>遗传物",
        "utf-8",
    )

    slides = parse_document(path)

    assert "细胞核是控制中心" in "\n".join(s.text for s in slides)


def test_htm_suffix_also_reads(tmp_path: Path) -> None:
    """.htm 老后缀一样收。"""
    path = _write(
        tmp_path / "简页.htm",
        "<html><body><p>蒸腾作用带走水分</p></body></html>",
        "utf-8",
    )

    assert probe(path).chars > 0
    assert "蒸腾作用带走水分" in "\n".join(s.text for s in parse_document(path))


def test_html_files_pass_the_gate(tmp_path: Path) -> None:
    """准入名单放行 .html/.htm；拒收话术里不再把网页当老 doc。"""
    html = _write(tmp_path / "资料.html", "<html><body><p>正文</p></body></html>", "utf-8")
    htm = _write(tmp_path / "资料.htm", "<html><body><p>正文</p></body></html>", "utf-8")

    assert materials.usable(html)
    assert materials.usable(htm)


def test_html_file_can_be_the_deck(tmp_path: Path) -> None:
    """网页也能当课件：和其他格式同一条漏斗，没有体量闸。"""
    _write(
        tmp_path / "网页课件.html",
        "<html><body><h1>光合作用</h1><p>绿色植物利用光能合成有机物。</p></body></html>",
        "utf-8",
    )

    lesson = load_lesson(tmp_path)

    assert lesson.page_count > 0
    assert [item["role"] for item in lesson.sources] == ["main"]
    assert any("光合作用" in chunk.text for chunk in lesson.chunks)
