from __future__ import annotations

from pathlib import Path

import pptx
import pytest
from pptx import Presentation

from digital_human import lesson as lesson_module
from digital_human.config import Settings
from digital_human.lesson import LessonError, _parse_pptx, _strip_media_refs, load_lesson


def _make_pptx(path: Path, pages: int = 5, hidden: set[int] | None = None) -> Path:
    hidden = hidden or set()
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for number in range(1, pages + 1):
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = f"第 {number} 页"
        slide.placeholders[1].text = f"第 {number} 页的正文内容"
    for number in hidden:
        prs.slides[number - 1].element.set("show", "0")
    prs.save(str(path))
    return path


def test_hidden_slides_are_kept_but_marked_not_in_the_show(tmp_path: Path) -> None:
    """隐藏页照样读进课件：编辑状态下老师会停在它上面提问。

    但它不参与放映，所以 show_index 记 0，其余页按放映顺序排。
    """
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=5, hidden={3})
    slides = _parse_pptx(pptx_path)
    assert [slide.index for slide in slides] == [1, 2, 3, 4, 5]
    assert [slide.show_index for slide in slides] == [1, 2, 0, 3, 4]
    assert slides[2].title == "第 3 页"
    assert "正文内容" in slides[2].text


def test_recache_keeps_supplement_from_another_folder(tmp_path: Path) -> None:
    """缓存重建要按当初记下的路径找回资料：跨文件夹的资料不能因此消失（D11）。"""
    from digital_human.lesson import Lesson, SlideRecord, _recache

    deck_dir = tmp_path / "课件"
    deck_dir.mkdir()
    ref_dir = tmp_path / "资料"
    ref_dir.mkdir()
    main = deck_dir / "主课件.md"
    main.write_text("# 极限\n\n极限的定义。", encoding="utf-8")
    ref = ref_dir / "补充.md"
    ref.write_text("# 补充\n\n补充资料里的关键句。", encoding="utf-8")

    cached = Lesson(
        lesson_id="cross",
        title="极限",
        root=str(main),
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="极限", text="极限的定义。")],
        chunks=[],
        sources=[
            {"name": main.name, "type": "md", "role": "main", "path": str(main)},
            {"name": ref.name, "type": "md", "role": "supplement", "path": str(ref)},
        ],
    )
    result = _recache(cached, tmp_path / "lesson.json", "digest")
    assert any("补充资料里的关键句" in chunk.text for chunk in result.chunks)


def test_gbk_markdown_is_decoded_not_garbled(tmp_path: Path) -> None:
    """老中文 .md 是 GBK：按 utf-8 硬读会乱码，要退回 gb18030（D17）。"""
    path = tmp_path / "老教案.md"
    path.write_bytes("# 极限\n\n极限的定义。".encode("gbk"))
    slides = lesson_module._parse_markdown(path)
    assert slides[0].title == "极限"
    assert "极限的定义" in slides[0].text


def test_on_demand_page_image_is_written_back_to_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """按需看图读到的页写回缓存：下次启动别再为同一页重新看图花钱（N3）。"""
    import asyncio
    import json

    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=1)
    monkeypatch.setattr(
        lesson_module, "_export_pages", lambda main, want: {i: b"png" for i in want}
    )

    class _Vision:
        async def read(self, image: bytes, *, mime: str = "image/jpeg") -> str:
            return "图里写着光合作用"

    lesson = load_lesson(pptx_path, Settings(mock=True), vision=None, image_scan=False)
    slide = lesson.slides[0]
    slide.image_status = "pending"
    cache_file = lesson_module.lessons_dir() / lesson.lesson_id / "lesson.json"
    lesson_module._write_cache(cache_file, "digest-n3", lesson)

    ok = asyncio.run(
        lesson_module.read_page_image(lesson, 1, Settings(mock=True), vision=_Vision())
    )
    assert ok
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    saved = cached["lesson"]["slides"][0]
    assert saved["image_status"] == "ready"
    assert saved["image_text"] == "图里写着光合作用"


def test_hash_files_reuses_digest_when_file_is_unchanged(tmp_path: Path) -> None:
    """文件没动就不重新整份读算哈希（N5）。"""
    deck = tmp_path / "a.md"
    deck.write_text("hello", encoding="utf-8")
    first = lesson_module._hash_files([deck])
    second = lesson_module._hash_files([deck])
    assert second == first
    assert lesson_module._file_digest.cache_info().hits >= 1
    deck.write_text("changed!", encoding="utf-8")
    assert lesson_module._hash_files([deck]) != first


def test_lesson_cache_keeps_only_the_newest_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """课件缓存只留最近若干份，旧的自动清掉（N6）。"""
    import os

    cache_root = tmp_path / "cache"
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: cache_root)
    keep = lesson_module.LESSON_CACHE_KEEP
    for index in range(keep + 2):
        folder = cache_root / f"k{index:03d}"
        folder.mkdir(parents=True)
        cache_file = folder / "lesson.json"
        cache_file.write_text("{}", encoding="utf-8")
        stamp = 1_700_000_000 + index
        os.utime(cache_file, (stamp, stamp))

    lesson_module._prune_lesson_cache()

    left = sorted(item.name for item in cache_root.iterdir() if item.is_dir())
    assert len(left) == keep
    assert "k000" not in left and "k001" not in left
    assert f"k{keep + 1:03d}" in left


def test_editing_page_is_the_slide_number_and_the_show_page_is_not(
    tmp_path: Path,
) -> None:
    """编辑报张号、放映报“第几张可见页”，两套号都得换成课件页。"""
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=6, hidden={2, 5})
    lesson = load_lesson(pptx_path, use_cache=False)
    # 编辑：1..6 全是张号，停在隐藏页上也能答
    for page in range(1, 7):
        assert lesson.page_for_edit(page) == page
    assert lesson.page_for_edit(7) is None
    # 放映：可见页只有 4 张，依次是课件第 1、3、4、6 张
    assert [lesson.page_for_show(number) for number in (1, 2, 3, 4)] == [1, 3, 4, 6]
    assert lesson.page_for_show(5) is None


def test_broken_title_shape_does_not_kill_the_whole_lesson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """标题形状读不出来（畸形 PPTX）不能连累整份课件。

    旧实现里 title_shape 只在 try 里赋值，`slides.title` 一抛异常它就未定义，
    紧接着的 `title_shape.shape_id` 直接 UnboundLocalError，老师看到的是"课件没读进来"。
    """

    class _Shapes:
        @property
        def title(self):
            raise ValueError("读不出标题")

        def __iter__(self):
            return iter(())

    class _Slide:
        def __init__(self) -> None:
            self.element = {}
            self.shapes = _Shapes()
            self.has_notes_slide = False

    class _Prs:
        def __init__(self) -> None:
            self.slides = [_Slide()]

    # pptx 改成用到才导入（启动省 190 ms），所以得打在 pptx 模块上，不能再打 lesson 模块
    monkeypatch.setattr(pptx, "Presentation", lambda _path: _Prs())

    slides = _parse_pptx(tmp_path / "broken.pptx")
    assert len(slides) == 1
    assert slides[0].title == ""
    assert slides[0].status == "image_only"


def test_load_lesson_reads_pptx_without_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: cache_root)

    folder = tmp_path / "lesson"
    folder.mkdir()
    _make_pptx(folder / "lesson.pptx", pages=4)

    result = load_lesson(folder, use_cache=False)
    assert result.mode == "text"
    assert result.pdf_path is None
    assert result.page_count == 4
    assert result.chunks
    assert any(chunk.page == 1 for chunk in result.chunks)


def test_old_ppt_gets_a_message_the_teacher_can_act_on(tmp_path: Path) -> None:
    """老师手上常是老 .ppt："只认 pptx" 说了等于没说，得告诉他另存一次。"""
    legacy = tmp_path / "老课件.ppt"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0")

    with pytest.raises(LessonError, match="另存为 pptx"):
        load_lesson(legacy, use_cache=False)


def test_empty_folder_says_what_is_missing(tmp_path: Path) -> None:
    folder = tmp_path / "空文件夹"
    folder.mkdir()

    with pytest.raises(LessonError, match="没有 pptx、pdf、docx、md、html"):
        load_lesson(folder, use_cache=False)


# ---------- 图片页：字都在图里，请看图模型抄一遍 ----------


class FakeVision:
    def __init__(
        self, text: str = "图里的字：差异是照见自己的明镜。", *, fail: bool = False
    ) -> None:
        self.text = text
        self.fail = fail
        self.calls = 0

    async def read(self, image: bytes, *, mime: str = "image/jpeg") -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("看图模型挂了")
        return self.text


def _make_pptx_with_picture(path: Path) -> Path:
    """一页图片页：整页只有一张画着字的 PNG，文本框一个字都抽不到。"""
    from PIL import Image, ImageDraw

    picture = path.parent / "page.png"
    image = Image.new("RGB", (800, 450), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 30), "差异是照见自己的明镜", fill="black")
    draw.text((30, 120), "在集体中完善自己", fill="black")
    image.save(picture)

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # 空白版式
    slide.shapes.add_picture(
        str(picture), 0, 0, width=prs.slide_width, height=prs.slide_height
    )
    prs.save(str(path))
    return path


def test_image_slide_text_comes_from_vision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")
    vision = FakeVision()

    lesson = load_lesson(pptx_path, Settings(mock=True), vision=vision)

    slide = lesson.slides[0]
    assert slide.status == "ready"
    assert "照见自己的明镜" in slide.text
    assert vision.calls == 1
    # 抄来的字要进检索：问到这一页时模型才看得见
    assert any("照见自己的明镜" in chunk.text for chunk in lesson.chunks)

    # 第二次读同一份课件：缓存里已有抄好的字，不再花看图的钱
    again = FakeVision()
    cached = load_lesson(pptx_path, Settings(mock=True), vision=again)
    assert again.calls == 0
    assert cached.slides[0].text == slide.text


def test_vision_failure_skips_only_that_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看图挂了只丢那一页的字，课件照样能读、能上课。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")

    lesson = load_lesson(pptx_path, Settings(mock=True), vision=FakeVision(fail=True))

    assert lesson.slides[0].status == "image_only"
    assert lesson.page_count == 1


# ---------- 识别课件图片：每页整页导给看图模型，不做挑拣 ----------


def test_image_scan_reads_every_page_and_keeps_the_original_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开着图片识别的页：图说单独存，页面原有文字一个字都不动。

    图片页常常是"一张大图 + 几个标题字"，只留图说会丢标题，只留文字会丢图。
    """
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    asked: list[list[int]] = []

    def fake_export(main: Path, want: list[int]) -> dict[int, bytes]:
        asked.append(list(want))
        return {index: b"png" for index in want}

    monkeypatch.setattr(lesson_module, "_export_pages", fake_export)
    vision = FakeVision("一湖碧水，后面是雪山和松林。")

    lesson = load_lesson(
        pptx_path, Settings(mock=True), vision=vision, image_scan=True
    )

    # 每页都导、每页都看，不挑“字少”的页
    assert asked == [[1, 2]]
    assert vision.calls == 2
    for slide in lesson.slides:
        assert slide.image_text == "一湖碧水，后面是雪山和松林。"
        assert "正文内容" in slide.text


def test_image_scan_off_never_exports_whole_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开关关着：和以前一模一样，不整页导、不多看图。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    called: list[object] = []
    monkeypatch.setattr(
        lesson_module, "_export_pages", lambda *args: called.append(args) or {}
    )

    lesson = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision(), image_scan=False
    )

    assert called == []
    assert all(not slide.image_text for slide in lesson.slides)


def test_enabling_image_scan_rescans_the_old_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """老师事后才打开开关：同一份课件命中旧缓存也要补扫，不能还是旧答案。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)

    first = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision(), image_scan=False
    )
    assert all(not slide.image_text for slide in first.slides)

    monkeypatch.setattr(
        lesson_module,
        "_export_pages",
        lambda main, want: {index: b"png" for index in want},
    )
    again = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision("图说"), image_scan=True
    )

    assert all(slide.image_text == "图说" for slide in again.slides)


def test_scan_falls_back_to_embedded_pictures_when_export_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """机器上没装 Office、整页导不出来：退回抽嵌入图，课照上，不报错。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")
    monkeypatch.setattr(lesson_module, "_export_pages", lambda main, want: {})

    lesson = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision(), image_scan=True
    )

    assert lesson.slides[0].status == "ready"
    assert "照见自己的明镜" in lesson.slides[0].text
    # 退回了旧办法，老师也得知道这次没走整页看图
    assert any("整页导不出图" in item for item in lesson.warnings)


def test_scan_tells_the_teacher_which_pages_it_could_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """某几页看图失败不能只在日志里写：老师要当场知道哪几页答不上。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    monkeypatch.setattr(
        lesson_module, "_export_pages", lambda main, want: {index: b"png" for index in want}
    )

    lesson = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision(fail=True), image_scan=True
    )

    assert any("第 1、2 页图片没读出" in item for item in lesson.warnings)


def test_scan_also_reports_pages_that_failed_to_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """导出失败的那页和看图失败一样，都算“这页图片没读出”。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    monkeypatch.setattr(lesson_module, "_export_pages", lambda main, want: {1: b"png"})

    lesson = load_lesson(
        pptx_path, Settings(mock=True), vision=FakeVision("图说"), image_scan=True
    )

    assert lesson.slides[0].image_text == "图说"
    assert any("第 2 页图片没读出" in item for item in lesson.warnings)


def test_second_mount_does_not_rescan_pages_that_came_back_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """空白页读不出字：第二次挂载不许再整本导图、再问一遍模型（D3）。

    判据要是"没有图说"，这些页永远满足条件，开关开着就每次挂载全量重扫，
    重复花钱、越用越慢。
    """
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    exports: list[int] = []

    def export(main, want):
        exports.append(len(want))
        return {index: b"png" for index in want}

    monkeypatch.setattr(lesson_module, "_export_pages", export)
    vision = FakeVision("")               # 两页都是空白页，读回来一个字都没有

    first = load_lesson(
        pptx_path, Settings(mock=True), vision=vision, image_scan=True
    )
    assert exports == [2]
    assert first.image_scanned is True

    load_lesson(pptx_path, Settings(mock=True), vision=vision, image_scan=True)

    assert exports == [2]                 # 第二次挂载没再导图
    assert vision.calls == 2              # 也没再问第二遍模型


def test_pages_that_failed_to_export_are_not_retried_on_every_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """导不出图的页不影响"扫过了"这个结论：第二次挂载别再导一遍（D3）。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx(tmp_path / "lesson.pptx", pages=2)
    exports: list[int] = []

    def export(main, want):
        exports.append(len(want))
        return {1: b"png"}                # 第 2 页导不出来

    monkeypatch.setattr(lesson_module, "_export_pages", export)
    vision = FakeVision("图说")

    first = load_lesson(pptx_path, Settings(mock=True), vision=vision, image_scan=True)
    again = load_lesson(pptx_path, Settings(mock=True), vision=vision, image_scan=True)

    assert first.image_scanned is True
    assert again.image_scanned is True
    assert exports == [2]
    assert vision.calls == 1              # 只有导出的那页问过模型
    assert any("第 2 页图片没读出" in item for item in again.warnings)


def test_fallback_scan_still_counts_as_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """整页导不出、退回抽嵌入图也没读出字：这份也算扫过了，别再每次挂载重试（D3）。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")
    exports: list[int] = []

    def export(main, want):
        exports.append(len(want))
        return {}

    monkeypatch.setattr(lesson_module, "_export_pages", export)
    vision = FakeVision("")               # 读出来是空的

    first = load_lesson(pptx_path, Settings(mock=True), vision=vision, image_scan=True)
    assert first.image_scanned is True

    load_lesson(pptx_path, Settings(mock=True), vision=vision, image_scan=True)
    assert exports == [1]



def test_default_vision_stays_off_without_a_key() -> None:
    """没配 Key：不建看图模型，读课件不联网。"""
    assert lesson_module._default_vision(Settings(api_key=None)) is None
    assert lesson_module._default_vision(Settings(api_key="k")) is not None
    # 真账在 provider_keys 里时也要认，不能只认派生的 api_key。
    assert lesson_module._default_vision(
        Settings(provider_keys={"dashscope": "k"}, api_key=None)
    ) is not None


def test_scanned_pdf_pages_go_through_vision_when_full_scan_is_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """主动打开整书图片识别：扫描版 PDF 渲染成图喂看图模型。"""
    from PIL import Image, ImageDraw

    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf_path = tmp_path / "scan.pdf"
    image = Image.new("RGB", (1000, 560), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), "集体生活发展个性", fill="black")
    image.save(pdf_path, format="PDF")

    vision = FakeVision("扫描页：集体生活发展个性。")
    lesson = load_lesson(
        pdf_path, Settings(mock=True, image_scan=True), vision=vision, image_scan=True
    )

    assert vision.calls == 1
    assert "集体生活发展个性" in lesson.slides[0].image_text
    assert lesson.slides[0].status == "ready"


def test_scanned_pdf_does_not_burn_vision_on_every_page_without_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没开整书识别：有 Key 也不自动整本读，只保留页码等老师问到当前页。"""
    from PIL import Image

    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf_path = tmp_path / "scan.pdf"
    Image.new("RGB", (1000, 560), "white").save(pdf_path, format="PDF")
    vision = FakeVision("不该自动调用")

    first = load_lesson(pdf_path, Settings(mock=True), vision=vision)
    second = load_lesson(pdf_path, Settings(mock=True), vision=vision)

    assert vision.calls == 0
    assert first.slides[0].status == "needs_ocr"
    assert second.slides[0].status == "needs_ocr"
    assert any("图片识别" in item for item in second.warnings)


def test_one_page_read_on_demand_does_not_trigger_full_book_scan_next_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """已经读出一页后，其余扫描页仍不能在下次启动时被整本自动识别。"""
    from PIL import Image

    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf_path = tmp_path / "scan.pdf"
    Image.new("RGB", (1000, 560), "white").save(pdf_path, format="PDF")
    first = load_lesson(pdf_path, Settings(mock=True), vision=FakeVision())
    first.slides[0].image_status = "ready"
    first.slides[0].image_text = "只读过这一页"
    lesson_module._persist_lesson(first)

    vision = FakeVision("不该自动读其余页")
    second = load_lesson(pdf_path, Settings(mock=True), vision=vision)

    assert vision.calls == 0
    assert second.slides[0].image_text == "只读过这一页"


def test_legacy_ocr_text_does_not_hide_an_image_book_from_the_cache_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧缓存没有 native_text，且 OCR 已写回 text：仍不许整本自动补读。"""
    from PIL import Image

    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf_path = tmp_path / "scan.pdf"
    Image.new("RGB", (1000, 560), "white").save(pdf_path, format="PDF")
    first = load_lesson(pdf_path, Settings(mock=True), vision=FakeVision())
    first.slides[0].text = "旧版本 OCR 写回来的字"
    first.slides[0].status = "ready"
    first.slides[0].image_status = "ready"
    first.slides[0].image_text = "旧图说"
    payload = first.to_dict()
    for slide in payload["slides"]:
        slide.pop("native_text", None)
    cache_file = lesson_module.lessons_dir() / first.lesson_id / "lesson.json"
    import json

    data = json.loads(cache_file.read_text(encoding="utf-8"))
    data["lesson"]["slides"] = payload["slides"]
    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    vision = FakeVision("不该自动读其余页")
    second = load_lesson(pdf_path, Settings(mock=True), vision=vision)

    assert vision.calls == 0
    assert second.slides[0].native_text is False


def test_legacy_ocr_cache_rechecks_real_native_text_instead_of_assuming_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有原生文字、也曾整页识图的旧缓存：补认后不能被误报成扫描书。"""
    pytest.importorskip("pypdfium2")
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf = tmp_path / "text-with-vector.pdf"
    from tests.test_materials import _write_pages

    _write_pages(pdf, ["第一页有原生文字", "第二页也有原生文字"])
    first = load_lesson(pdf, Settings(mock=True), vision=FakeVision())
    for slide in first.slides:
        slide.image_status = "ready"
        slide.image_text = "整页识图结果"
    payload = first.to_dict()
    cache_file = lesson_module.lessons_dir() / first.lesson_id / "lesson.json"
    import json

    data = json.loads(cache_file.read_text(encoding="utf-8"))
    for item in payload["slides"]:
        item.pop("native_text", None)
    data["lesson"]["slides"] = payload["slides"]
    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    second = load_lesson(pdf, Settings(mock=True), vision=FakeVision())

    assert all(slide.native_text is True for slide in second.slides)
    assert lesson_module._pdf_is_image_book(str(pdf), second.slides) is False


def test_a_vector_only_pdf_page_still_counts_as_a_visual_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """公式/图表常是矢量路径：没有位图对象也必须保留读图和“看不到”提示。"""
    pytest.importorskip("pypdfium2")
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf = tmp_path / "vector.pdf"
    stream = b"0 0 1 RG 5 w 70 70 m 200 200 l S"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] "
            b"/Contents 4 0 R /Resources << >> >>"
        ),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode() + b"\n%%EOF\n"
    )
    pdf.write_bytes(bytes(out))

    lesson = load_lesson(
        pdf,
        Settings(mock=True, image_scan=True),
        vision=FakeVision("矢量图内容"),
        image_scan=True,
    )

    assert lesson.slides[0].image_status == "ready"
    assert "矢量图内容" in lesson.slides[0].image_text


def test_a_blank_pdf_page_is_not_reported_as_an_invisible_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真正没有图也没有字的空白页：不算“有图没读到”，不触发看图。"""
    pytest.importorskip("pypdfium2")
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pdf = tmp_path / "blank.pdf"
    # 复用测试模块的最小 PDF 写字器（空内容页，不含图片对象）。
    from tests.test_materials import _write_pages

    _write_pages(pdf, ["", ""])
    lesson = load_lesson(pdf, Settings(mock=True), vision=FakeVision())

    assert all(slide.image_status == "none" for slide in lesson.slides)
    assert all(slide.media_unavailable is False for slide in lesson.slides)


def test_cached_image_pages_are_enriched_on_second_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看图功能上线前读过的课（缓存里图片页空着）：再读时补看图、重建检索、写回缓存。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")

    # 第一次读时看图挂了（相当于旧版本/断网）：留下图片页为空的缓存
    first = load_lesson(pptx_path, Settings(mock=True), vision=FakeVision(fail=True))
    assert first.slides[0].status == "image_only"

    # 第二次读：缓存命中但图片页空着 → 补读
    second = load_lesson(pptx_path, Settings(mock=True), vision=FakeVision())
    assert second.slides[0].status == "ready"
    assert "照见自己的明镜" in second.slides[0].text
    assert any("照见自己的明镜" in chunk.text for chunk in second.chunks)

    # 第三次读：缓存里已经是读好的，直接返回
    third = load_lesson(pptx_path, Settings(mock=True), vision=FakeVision())
    assert third.slides[0].status == "ready"
    assert third.slides[0].text == second.slides[0].text


def test_no_key_keeps_old_cache_as_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没 Key：旧缓存原样返回，不试图补读、也不报错。"""
    monkeypatch.setattr(lesson_module, "lessons_dir", lambda: tmp_path / "cache")
    pptx_path = _make_pptx_with_picture(tmp_path / "lesson.pptx")
    load_lesson(pptx_path, Settings(mock=True), vision=FakeVision(fail=True))

    cached = load_lesson(pptx_path, Settings(mock=True))

    assert cached.slides[0].status == "image_only"


# ---------- 没有体量闸：大书也能当课件 ----------


def _huge_book(folder: Path) -> Path:
    path = folder / "丁-大书.md"
    path.write_text("# 大书\n\n" + "这是书里的正文。" * 30000, encoding="utf-8")
    return path


def test_a_huge_book_can_be_the_deck(tmp_path: Path) -> None:
    """二十万字的书：也能当课件；整份读不完由漏斗按页摘录，不在这一层拦。"""
    _huge_book(tmp_path)

    lesson = load_lesson(tmp_path)

    assert lesson.page_count > 0
    assert [item["role"] for item in lesson.sources] == ["main"]
    assert all(chunk.page is not None for chunk in lesson.chunks)


def test_a_deck_beside_a_huge_book_still_wins(tmp_path: Path) -> None:
    """同一文件夹里先按名字排到的那份当课件——不再按体量挑。"""
    _make_pptx(tmp_path / "7.2.pptx", pages=3)
    _huge_book(tmp_path)

    lesson = load_lesson(tmp_path)

    assert lesson.page_count == 3
    assert [item["role"] for item in lesson.sources] == ["main", "supplement"]
    assert any(chunk.page is None for chunk in lesson.chunks)


def test_a_presented_huge_book_becomes_the_deck(tmp_path: Path) -> None:
    """放映/点定的是大书：它就是课件；多大都不再降级成"只是资料"。"""
    book = _huge_book(tmp_path)

    lesson = load_lesson(tmp_path, main_file=book)

    assert lesson.page_count > 0
    assert [item["role"] for item in lesson.sources] == ["main"]


def _make_docx(path: Path, paragraphs: list[str]) -> Path:
    """手写一个最小 docx：教案多半是它，读它只为了字。"""
    import zipfile

    body = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)
    return path


def test_media_refs_are_removed_before_chunking() -> None:
    """整行的图片占位和裸 URL 不进切片：它们对回答没用，还白占上下文。"""
    text = (
        "第一段正文。\n"
        "![image](https://cdn-mineru.example/a.jpg)\n"
        "https://cdn-mineru.example/b.jpg\n"
        "第二段正文。"
    )
    cleaned = _strip_media_refs(text)
    assert "第一段正文" in cleaned
    assert "第二段正文" in cleaned
    assert "![image]" not in cleaned
    assert "https://" not in cleaned


def test_a_docx_supplement_is_read_as_docx(tmp_path: Path) -> None:
    """教案是 docx：以前按 markdown 读，二进制读出来是乱的，等于没读。"""
    _make_pptx(tmp_path / "7.2.pptx", pages=2)
    _make_docx(tmp_path / "教案.docx", ["教学目标", "理解极限的定义"])

    lesson = load_lesson(tmp_path)

    body = "".join(chunk.text for chunk in lesson.chunks if chunk.page is None)
    assert "理解极限的定义" in body


def test_a_docx_without_headings_does_not_use_its_filename_as_a_chapter(tmp_path) -> None:
    """无标题 Word 整份算一章、标题是文件名：切块时别把文件名当章名（审查问题 9）。

    当了章名，扩章就把整份四万字从头装进提示词；不当章名，命中哪段回哪段。
    """
    import zipfile
    body = "".join(f"<w:p><w:r><w:t>第{index}段：教案内容。</w:t></w:r></w:p>" for index in range(40))
    path = tmp_path / "教案.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    lesson = load_lesson(path)                      # 当主讲件读
    assert lesson.chunks
    assert all(chunk.heading == "" for chunk in lesson.chunks), "文件名被当成了章名"

    # 当资料读（有页的 pptx 当主讲件，docx 跟在旁边）：同一口径
    deck = _make_pptx(tmp_path / "课件.pptx")
    lesson2 = load_lesson(deck, files=[deck, path])
    docx_chunks = [c for c in lesson2.chunks if c.file == "教案.docx"]
    assert docx_chunks and all(c.heading == "" for c in docx_chunks), "资料侧把文件名当成了章名"
