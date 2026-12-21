from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from .config import Settings, lessons_dir, log
from .providers.base import Vision

SUPPORTED_SUFFIXES = {".pptx", ".pdf", ".md", ".markdown", ".docx", ".html", ".htm"}
# 只认 docx：老 .doc 是二进制格式，不加库读不了。老师手上的教案多半是 docx。
PREP_DIR_NAME = "备课笔记"    # 老版本往这里写过笔记，现在只用于拖文件夹时跳过；不写也不读

# pdf 抽样：头几页判是不是扫描版，头尾各取几页里最密的那页外推全书字数。
# 只翻这几页（几十毫秒），不逐页解析整本——拖文件夹时逐页解析会累加成几十秒。
SCAN_HEAD_PAGES = 5
PROBE_PAGES = 3
SCAN_PAGE_RATIO = 0.5
SCAN_MIN_PAGES = 4


_HEADING_RE = re.compile(r"^#{1,3}\s+(.*)$")


class LessonError(RuntimeError):
    pass


@dataclass
class SlideRecord:
    index: int
    title: str
    text: str
    notes: str = ""
    kind: str = "slide"
    status: str = "ready"
    # 放映序号：隐藏页不参与放映，记 0。编辑窗口报的页码就是 index 本身；
    # 放映窗口报的是“第几张可见页”，得靠这个换成张号。
    show_index: int = 0
    # 整页看图读到的内容（开了图片识别才会有）。单独存，不覆盖页面原有文字：
    # 图片页往往是"一张图 + 几个标题字"，两者都要，缺一个就答不全。
    image_text: str = ""
    # 这一页的图读没读：none（没图）/ pending（有图待读）/ ready / unavailable
    image_status: str = "none"
    # 这一页有没有视频/媒体、图表：读不出时要把"看不到画面"说清楚
    has_media: bool = False
    has_chart: bool = False
    # PDF 这一页原本有没有文字层。OCR 读出的字会写回 text，不能反过来
    # 用 text 判断它是不是扫描页；旧缓存没有这个字段时为 None。
    native_text: bool | None = None

    @property
    def media_unavailable(self) -> bool:
        """这一页有媒体/图表，但画面内容没读到。

        `none`（没开看图）、`pending`（还没读）、`unavailable`（读了失败）
        都算“没看到”；只有真读到（`ready` 且有图说）才算看见。
        老师要的是“这页里的图/视频它到底有没有看到”，不能因为正文还有字
        就把这句话咽回去。
        """
        # 纯图片页（没有正文/备注、图又没读出来）也算“没看到画面”：
        # 它和视频/图表页一样，不能让模型拿空白页硬编。
        picture_only = (
            self.image_status in ("pending", "unavailable")
            and not (self.text or "").strip()
            and not (self.notes or "").strip()
        )
        if not (self.has_media or self.has_chart or picture_only):
            return False
        return not (self.image_status == "ready" and self.image_text.strip())


@dataclass
class ChunkRecord:
    id: int
    page: int | None
    source: str
    text: str
    heading: str = ""
    kind: str = "slide"
    # 这段属于哪个文件。漏斗按文件分账（不再按"主讲件/资料"），
    # 缓存里的旧记录没有这字段，读到空串时退回 source。
    file: str = ""


@dataclass
class Lesson:
    lesson_id: str
    title: str
    root: str
    pdf_path: str | None
    mode: str
    slides: list[SlideRecord]
    chunks: list[ChunkRecord]
    sources: list[dict]
    warnings: list[str] = field(default_factory=list)
    # 这份课件的图是不是已经"整页导出＋看图"扫过一轮了。扫过就算数：某几页是空白、
    # 导不出图、模型读不出字，都只说明那几页没字可捞，不说明该再扫一遍（D3）。
    image_scanned: bool = False

    @property
    def page_count(self) -> int:
        return len(self.slides)

    @property
    def has_real_pages(self) -> bool:
        """这份文件的「第 N 页」是不是真页码。

        pptx 的张、pdf 的页是真页码，老师翻到哪就是哪；docx / md / html 是按标题或长度
        切出来的"块"，块号只是个序号——老师问「第 3 页」时拿块号顶页码，就是一本正经讲错页
        （审查问题 3）。
        """
        return bool(self.slides) and all(
            slide.kind in ("slide", "page") for slide in self.slides
        )

    def page_for_edit(self, page: int | None) -> int | None:
        """编辑状态的页码就是张号（隐藏页也算一张），直接就是课件的页号。

        旧版本把隐藏页整个跳过，停在隐藏页上只能答“页码没读到”。现在隐藏页也在
        `slides` 里，编辑状态下停哪页答哪页——老师备课本来就会翻隐藏页。
        不存在的张号返回 None，绝不拿隔壁页凑。
        """
        if page is None:
            return None
        return page if any(slide.index == page for slide in self.slides) else None

    def page_for_show(self, position: int | None) -> int | None:
        """放映时 PowerPoint 报的是“第几张可见页”，换成课件的张号。

        隐藏页不参与放映，两个号常常对不上：第 3 张藏起来了，放映第 3 页
        其实是课件第 4 张。
        """
        if position is None:
            return None
        for slide in self.slides:
            if slide.show_index == position:
                return slide.index
        return None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Lesson:
        slides: list[SlideRecord] = []
        for item in data.get("slides", []):
            known = {field for field in SlideRecord.__dataclass_fields__}
            slide = SlideRecord(**{key: value for key, value in item.items() if key in known})
            if item.get("kind") == "page" and "native_text" not in item:
                # 先保留 None：缓存命中后从 PDF 实物补认。实物打不开时才用
                # 旧文本作兼容线索；不能因为曾整页识图就误判它没有文字层。
                slide.native_text = None
            if "image_status" not in item:
                if slide.image_text:
                    slide.image_status = "ready"
                elif slide.status in ("image_only", "needs_ocr"):
                    slide.image_status = "pending"
                else:
                    slide.image_status = "none"
            slides.append(slide)
        return cls(
            lesson_id=data["lesson_id"],
            title=data["title"],
            root=data["root"],
            pdf_path=data.get("pdf_path"),
            mode=data.get("mode", "image"),
            slides=slides,
            chunks=[ChunkRecord(**item) for item in data.get("chunks", [])],
            sources=data.get("sources", []),
            warnings=data.get("warnings", []),
            image_scanned=bool(data.get("image_scanned", False)),
        )


def load_lesson(
    path: str | Path,
    settings: Settings | None = None,
    *,
    use_cache: bool = True,
    main_file: str | Path | None = None,
    vision: Vision | None = None,
    image_scan: bool | None = None,
    on_status: Callable[[str], None] | None = None,
    files: list[str | Path] | None = None,
    allow_main: bool = True,
) -> Lesson:
    """读一份课件或一整个文件夹。

    `main_file` 是老师亲手选的那一份主讲件：文件夹里可能放着两版课件，
    不指定就只能按“最大的那份”猜，很容易猜到他不想放的那一版。

    `vision` 不传时，正式模式（有 Key）会自己建一个看图模型，把"字都在
    图片里"的页（截图页、扫描页）抄成文字；传 None 也没有 Key 就跳过。
    抄到的字写进课件缓存，第二次读同一份课件不再调看图模型。

    `image_scan` 是老师设置里的“识别课件图片”。开着就每页整页导出交给
    看图模型，不做任何挑拣；关着只补空白页（旧行为）。

    `allow_main=False`：这一课明确不要课本（老师把当前课件移除了，或者只剩资料）。
    此时即使清单里还有够格的文件也不自动挑一份，避免"删了又自己长回来"。
    """
    settings = settings or Settings()
    root = Path(path).expanduser().resolve()
    picked = None
    if files is not None:
        # 老师拖进框里的那几份：只读它们，不再去扫同目录——桌面上躺着几十份
        # 别的课件，一扫就会把它们全读进来，既慢又干扰上课。
        picked = []
        for raw in files:
            item = Path(raw).expanduser().resolve()
            if item.is_file() and item.suffix.lower() in SUPPORTED_SUFFIXES:
                picked.append(item)
    files_iter = picked if picked is not None else _iter_files(root)
    if not files_iter:
        if root.is_file():
            if root.suffix.lower() == ".ppt":
                raise LessonError("课件读不了：另存为 pptx 再试")
            raise LessonError("课件读不了：只认 pptx、pdf、docx、md、html")
        if picked is not None:
            raise LessonError("拖进来的文件读不了：只认 pptx、pdf、docx、md、html")
        raise LessonError("这个文件夹里没有 pptx、pdf、docx、md、html")

    files = files_iter

    prefer = Path(main_file).expanduser().resolve() if main_file else None
    if prefer is None and root.is_file():
        # 老师直接把一份文件交进来，这就是显式选择：单份 docx 教案也能当课本。
        prefer = root
    main = _choose_main(files, prefer) if allow_main else None
    digest = _hash_files(files, main)
    lesson_id = digest[:12]
    cache_dir = lessons_dir() / lesson_id
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "lesson.json"

    scan = settings.image_scan if image_scan is None else image_scan
    if use_cache and cache_file.exists():
        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                payload.get("version") == CACHE_VERSION
                and payload.get("source_hash") == digest
            ):
                cached = Lesson.from_dict(payload["lesson"])
                if cached.pdf_path is None or Path(cached.pdf_path).exists():
                    if cached.pdf_path and any(
                        slide.native_text is None for slide in cached.slides
                    ):
                        _hydrate_pdf_page_flags(cached)
                        _write_cache(cache_file, digest, cached)
                    if not scan and _pdf_is_image_book(cached.pdf_path, cached.slides):
                        _warn(
                            cached.warnings,
                            "这份 PDF 主要是图片：现在可按当前页读图；"
                            "要整本书检索，请在设置里打开「图片识别」后重新备课",
                        )
                        # 即使已经按需读出过一页，其余页也只能等老师问到；
                        # 主动打开整书图片识别后才允许整本补扫。
                        return cached
                    reader = vision or _default_vision(settings)
                    if scan and reader is not None:
                        # 开了图片识别但这份缓存还没整页扫过：补扫一次再返回，
                        # 不然老师打开开关、重启程序，看到的还是同一份旧答案。
                        # 判据是"扫过没有"，不是"有没有图说"：空白页、导不出图的页
                        # 本来就读不出字，拿它当"没扫过"等于每次挂载都把整本重扫
                        # 一遍，反复花钱、越用越慢（D3）。
                        if not cached.image_scanned:
                            return _enrich_scanned_lesson(
                                cached, main, reader, on_status, cache_file, digest
                            )
                        return cached
                    if not any(
                        slide.image_status == "pending"
                        or slide.status == "image_only"
                        for slide in cached.slides
                    ):
                        return cached
                    # 旧缓存：看图读字上线前读的课，图片页还空着。补读一次、
                    # 写回缓存；没 Key 就拿旧缓存将就用，别挡上课。
                    if reader is None:
                        return cached
                    return _enrich_cached_lesson(
                        cached, main, reader, on_status, cache_file, digest
                    )
        except (OSError, ValueError, KeyError, TypeError):
            pass

    warnings: list[str] = []
    pdf_path: str | None = None
    mode = "text"
    slides: list[SlideRecord] = []
    title = root.stem

    # 没有课本是合法状态（只拖了资料、或者这课没有能读的课件）：一字页都不拆，
    # 照样把资料切成片段，提问时按问题去里面捞。
    if main is not None and main.suffix.lower() == ".pptx":
        # 直接读 PPTX 的文字与备注，不再转 PDF：老师用 PowerPoint/WPS 自己放映，
        # 程序只关心“这一页讲了什么”，不需要页面图像。
        slides = _parse_pptx(main)
        title = _pptx_title(main) or next((s.title for s in slides if s.title), "") or root.stem
    elif main is not None and main.suffix.lower() == ".pdf":
        mode = "image"
        pdf_path = str(main)
        slides = _parse_pdf(main)
        title = next((s.title for s in slides if s.title), "") or root.stem
    elif main is not None and main.suffix.lower() == ".docx":
        # 教案当主课件：没有"页"，按标题/长度切成块，页码就按块号算
        slides = _parse_docx(main)
        title = next((s.title for s in slides if s.title), "") or root.stem
    elif main is not None:
        slides = _parse_markdown(main)
        title = next((s.title for s in slides if s.title), "") or root.stem

    sources: list[dict] = []
    if main is not None:
        sources.append(
            {"name": main.name, "type": main.suffix.lstrip("."),
             "role": "main", "path": str(main)}
        )
    supplements = [item for item in files if main is None or item != main]
    for item in supplements:
        sources.append(
            {"name": item.name, "type": item.suffix.lstrip("."),
             "role": "supplement", "path": str(item)}
        )

    # 字都在图片里的页（截图页、扫描页）先看图抄字，再建检索：
    # 这样 chunks、页笔记、当前页上下文全都自动用上抄来的字。
    reader = vision or _default_vision(settings)
    scanned = False
    # 纯扫描 PDF 默认也不整本自动识图：有 Key 不等于老师同意为整本书付费。
    # 它保留真实页码，提问时只读当前页；要整本书进检索，必须主动开图片识别。
    pdf_pages_are_images = _pdf_is_image_book(
        str(main) if main is not None else None, slides
    )
    if (
        main is not None
        and reader is not None
        and main.suffix.lower() != ".docx"
        and not (pdf_pages_are_images and not scan)
    ):
        # docx 没有"页"可导：字在上面已经全抽出来了，再走一遍整页导出只会白跑一次 COM
        if scan:
            # 开了“识别课件图片”：每页整页导出，谁也不挑，图怎么贴都看得见
            slides = _scan_all_pages(main, slides, reader, on_status, warnings)
            scanned = True
        else:
            slides = _read_image_slides(main, slides, reader, on_status)

    if not scan and pdf_pages_are_images:
        _warn(
            warnings,
            "这份 PDF 主要是图片：现在可按当前页读图；"
            "要整本书检索，请在设置里打开「图片识别」后重新备课",
        )

    chunks = _build_chunks(
        slides, supplements, warnings, main.name if main is not None else ""
    )
    lesson = Lesson(
        lesson_id=lesson_id,
        title=title,
        root=str(root),
        pdf_path=pdf_path,
        mode=mode,
        slides=slides,
        chunks=chunks,
        sources=sources,
        warnings=warnings,
        image_scanned=scanned,
    )
    _write_cache(cache_file, digest, lesson)
    return lesson


def _iter_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in SUPPORTED_SUFFIXES else []
    result: list[Path] = []
    for item in root.rglob("*"):
        if not item.is_file():
            continue
        if item.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        parts = item.relative_to(root).parts
        if item.name.startswith("~$") or any(part.startswith(".") for part in parts):
            continue
        # 老版本在 备课笔记/ 里留过自己写的 md，读进来会变成“补充资料”，跳过
        if PREP_DIR_NAME in parts[:-1]:
            continue
        result.append(item)
    return sorted(result, key=lambda item: str(item).lower())


def _choose_main(files: list[Path], prefer: Path | None = None) -> Path | None:
    """挑「当前」那份；一份能读的都没有时返回 None。

    扁平后不按格式、也不按体量排队：老师点过的那份优先，没有就按清单顺序取第一份。
    唯一的门槛是"文件本身是否有效"（加密/损坏才跳过）；扫描版也能当当前文件，
    它有真实页码，问到哪一页再读那一页的图。多大都行——整份读不完由漏斗按页摘录。
    """
    order: list[Path] = []
    if prefer is not None and prefer in files:
        order.append(prefer)
    order.extend(item for item in files if item not in order)
    for item in order:
        check = _probe(item)
        if check.chars <= 0 and check.pages <= 0:
            # pages 有、字没有＝整页都是图：看图模型还能读，别当坏文件挡掉
            log(f"不当当前（文件读不开）：{item.name}")
            continue
        return item
    return None


@lru_cache(maxsize=64)
def _probe_cached(path: str, size: int, mtime: float) -> Probe:
    """探过的记着：同一份课件在一节课里会被读很多次，别每次都重新打开一遍。

    size/mtime 进键里，文件换了就自动重新探。
    """
    del size, mtime
    return probe(Path(path))


def _probe(path: Path) -> Probe:
    try:
        stat = path.stat()
    except OSError:
        return Probe()
    return _probe_cached(str(path), stat.st_size, stat.st_mtime)


@lru_cache(maxsize=256)
def _file_digest(path: str, size: int, mtime_ns: int) -> str:
    """单个文件的内容摘要：键里带 size+mtime，文件没动就不整份重读（N5）。"""
    del size, mtime_ns
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _hash_files(files: list[Path], main: Path | None = None) -> str:
    digest = hashlib.sha256()
    # 主讲件不同，同一批文件读出来的“这一课”也不一样，缓存不能混用
    if main is not None:
        digest.update(f"main:{main.name}".encode())
    for item in sorted(files, key=lambda path: str(path).lower()):
        digest.update(item.name.encode("utf-8"))
        stat = item.stat()
        digest.update(_file_digest(str(item), stat.st_size, stat.st_mtime_ns).encode("ascii"))
    return digest.hexdigest()


def _pptx_title(path: Path) -> str:
    # pptx / pypdfium2 都只在真读课件时才用；放模块顶层等于每次启动替它们买单
    # （实测 pptx 190 ms、pypdfium2 114 ms），桌宠干等这 300 毫秒没必要。
    from pptx import Presentation

    try:
        return (Presentation(str(path)).core_properties.title or "").strip()
    except Exception:
        return ""


def _shape_text(shape) -> str:
    parts: list[str] = []
    if getattr(shape, "has_text_frame", False):
        text = shape.text_frame.text.strip()
        if text:
            parts.append(text)
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _parse_pptx(path: Path) -> list[SlideRecord]:
    from pptx import Presentation

    prs = Presentation(str(path))
    slides: list[SlideRecord] = []
    shown = 0
    for raw_index, slide in enumerate(prs.slides, start=1):
        # 隐藏页照样读：编辑状态下老师会停在隐藏页上提问，那时它就是"当前页"。
        # 只是记 show_index=0，放映时自然不会把它当成第几张。
        hidden = slide.element.get("show") == "0"
        if not hidden:
            shown += 1
        index = raw_index
        # 畸形 PPTX 里 shapes.title 本身就可能抛异常；先置空，后面才不会拿未定义的名字
        title_shape = None
        try:
            title_shape = slide.shapes.title
            title = title_shape.text.strip() if title_shape is not None else ""
        except Exception:
            title = ""
            title_shape = None
        title_id = title_shape.shape_id if title_shape is not None else None
        body = "\n".join(
            filter(
                None,
                (
                    _shape_text(shape)
                    for shape in slide.shapes
                    if shape.shape_id != title_id
                ),
            )
        ).strip()
        notes = ""
        try:
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            notes = ""
        status = "ready" if body or notes else "image_only"
        has_picture = any(_iter_pictures(slide.shapes))
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        has_media = any(
            getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.MEDIA
            for shape in slide.shapes
        )
        has_chart = any(
            bool(getattr(shape, "has_chart", False)) for shape in slide.shapes
        )
        slides.append(
            SlideRecord(
                index=index,
                title=title,
                text=body,
                notes=notes,
                kind="slide",
                status=status,
                show_index=0 if hidden else shown,
                image_status="pending" if (status == "image_only" or has_picture) else "none",
                has_media=has_media,
                has_chart=has_chart,
            )
        )
    return slides


def _hydrate_pdf_page_flags(lesson: Lesson) -> None:
    """旧缓存没有原生文字/图片标记：用 PDF 实物补一次，之后不再猜。"""
    path = Path(lesson.pdf_path or "")
    if path.suffix.lower() != ".pdf" or not path.is_file():
        return
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        for slide in lesson.slides:
            if slide.native_text is not None:
                continue
            if slide.index < 1 or slide.index > len(doc):
                continue
            page = doc[slide.index - 1]
            try:
                native = bool(_pdf_page_text(doc, slide.index - 1).strip())
                slide.native_text = native
                if not native and slide.image_status in ("pending", "unavailable"):
                    slide.image_status = (
                        "pending" if _pdf_page_has_image(page) else "none"
                    )
            finally:
                page.close()
    except Exception as exc:
        log(f"补认 PDF 页面标记失败 {path.name}: {type(exc).__name__}: {exc}")
        for slide in lesson.slides:
            if slide.native_text is None:
                # 实物实在读不开才用旧文本兜底；不能把已读图直接等同于无文字层。
                slide.native_text = bool((slide.text or "").strip())
    finally:
        doc.close()


def _pdf_is_image_book(pdf_path: str | None, slides: list[SlideRecord]) -> bool:
    """整本书都没有文字层（允许个别页已按需读出图说）。

    不能只看是否还有 `needs_ocr`：只要有一页按需读成 ready，旧判断就会失效，
    下一次启动可能把其余页整本送去识图。这里以“有没有任何页面文字”为准。
    """
    if not pdf_path or Path(pdf_path).suffix.lower() != ".pdf" or not slides:
        return False
    if all(slide.native_text is not None for slide in slides):
        return not any(slide.native_text for slide in slides)
    # 兼容旧缓存：已读出图的页按无原生文字处理，避免 OCR 文本引起整本补扫。
    return not any(
        (slide.text or "").strip() and slide.native_text is not False
        for slide in slides
    )


def _pdf_page_has_image(page) -> bool:
    """这一页是否有可见画面（位图、矢量路径、图表/表单）。

    只枚举 IMAGE 会漏掉大量矢量图、公式和图表；但文字对象不算，否则所有
    有字页都会被当成图片页。真正没有任何绘制对象的空白页才返回 False。
    """
    try:
        import pypdfium2 as pdfium

        visual = [
            pdfium.raw.FPDF_PAGEOBJ_IMAGE,
            pdfium.raw.FPDF_PAGEOBJ_PATH,
            pdfium.raw.FPDF_PAGEOBJ_FORM,
            pdfium.raw.FPDF_PAGEOBJ_SHADING,
        ]
        return any(True for _ in page.get_objects(filter=visual))
    except Exception:
        # 老版本或对象枚举失败：保留旧行为，宁可让看图流程试一次，也不能漏图。
        return True


def _parse_pdf(path: Path) -> list[SlideRecord]:
    import pypdfium2 as pdfium

    slides: list[SlideRecord] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        for index in range(len(doc)):
            text = _pdf_page_text(doc, index)
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            title = lines[0][:60] if lines else ""
            native_text = bool(text.strip())
            status = "ready" if native_text else "needs_ocr"
            if native_text:
                has_image = True
            else:
                page = doc[index]
                try:
                    has_image = _pdf_page_has_image(page)
                finally:
                    page.close()
            slides.append(
                SlideRecord(
                    index=index + 1,
                    title=title,
                    text=text.strip(),
                    kind="page",
                    status=status,
                    show_index=index + 1,
                    image_status=(
                        "pending" if status == "needs_ocr" and has_image else "none"
                    ),
                    native_text=native_text,
                )
            )
    finally:
        doc.close()
    return slides


def _pdf_page_text(doc, index: int) -> str:
    """一页的文字层；这一页打不开就当没字（扫描页本来就没有）。"""
    try:
        page = doc[index]
    except Exception:
        return ""
    try:
        textpage = page.get_textpage()
        try:
            return textpage.get_text_range() or ""
        finally:
            textpage.close()
    except Exception:
        return ""
    finally:
        page.close()


def _markdown_sections(text: str) -> list[tuple[str, str]]:
    """按 Markdown 标题切段：[(标题, 正文), ...]。一个标题都没有就返回一段（标题为空）。"""
    sections: list[tuple[str, str]] = []
    title = ""
    body: list[str] = []
    for line in text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            if title or body:
                sections.append((title, "\n".join(body).strip()))
            title = match.group(1).strip()
            body = []
        else:
            body.append(line)
    if title or body:
        sections.append((title, "\n".join(body).strip()))
    if not sections:
        sections = [("", text.strip())]
    return sections


def _read_markdown_text(path: Path) -> str:
    """老中文 md 常是 GBK：先按 utf-8（带不带 BOM 都认），不行再按 gb18030（D17）。"""
    data = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _parse_markdown(path: Path) -> list[SlideRecord]:
    return _markdown_slides(_read_markdown_text(path), path.stem)


def _markdown_slides(text: str, stem: str) -> list[SlideRecord]:
    """按标题切段；一个标题都没有就整篇一段，交给 `_split_text` 按长度切。"""
    slides: list[SlideRecord] = []
    for index, (heading, content) in enumerate(_markdown_sections(text), start=1):
        slides.append(
            SlideRecord(
                index=index,
                title=heading or stem,
                text=content,
                kind="markdown",
                status="ready" if content else "image_only",
                show_index=index,
            )
        )
    return slides


# ---------- docx：教案多半是这个格式，读它只为"字" ----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# 中文 Word/WPS 有时把标题样式写成「标题 1」「1」，英文版是「Heading1」
_HEADING_STYLE = re.compile(r"^(?:heading|标题)?\s*(\d)$", re.IGNORECASE)


def _docx_text(path: Path) -> str:
    """把 docx 正文抽成纯文本：标题行补 # 前缀，表格一行一条。

    docx 就是个 zip，正文在 `word/document.xml`。用标准库读，**不引 python-docx**
    ——绿色版 exe 的体积是硬约束，而这里要的只是"字"，不要版式。
    """
    import zipfile
    from xml.etree import ElementTree

    try:
        with zipfile.ZipFile(path) as archive:
            raw = archive.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError, OSError):
        return ""
    try:
        document = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return ""

    body = document.find(f"{_W}body")
    lines: list[str] = []
    _docx_walk(body if body is not None else document, lines)
    return "\n".join(lines)


def _docx_walk(container, lines: list[str]) -> None:
    """按文档序把段落和表格收进 `lines`。

    内容控件（`w:sdt`）包住的段落也要收：Word 的封面页、日期拾取器、下拉列表都靠它，
    只读正文下一级的话，套在里面的段整段消失（审查问题 12）。控件正文在 `w:sdtContent` 里，
    钻进去按同样规则走一遍；`w:sdtPr` 是控件属性，没字。
    """
    for node in container:
        if node.tag == f"{_W}p":
            text = _docx_paragraph(node)
            if not text:
                continue
            level = _docx_heading_level(node)
            lines.append("#" * level + " " + text if level else text)
        elif node.tag == f"{_W}tbl":
            # 表格拍平成一行一条：教案里的"教学环节 | 时间 | 内容"要留着
            for row in node.iter(f"{_W}tr"):
                cells = [
                    " ".join(_docx_paragraph(p) for p in cell.iter(f"{_W}p"))
                    for cell in row.iter(f"{_W}tc")
                ]
                line = " | ".join(cell for cell in cells if cell)
                if line:
                    lines.append(line)
        elif node.tag == f"{_W}sdt":
            for inner in node.findall(f"{_W}sdtContent"):
                _docx_walk(inner, lines)


def _docx_paragraph(node) -> str:
    """一段里的文字。修订/超链接里的 run 都算，嵌套段落（文本框）不算。"""
    parts: list[str] = []
    _docx_collect(node, parts)
    return " ".join("".join(parts).split())


def _docx_collect(node, out: list[str]) -> None:
    for child in node:
        if child.tag == f"{_W}p":
            # 文本框藏在 run 里，里面又是一个 p：那是图上的字，不重复提取
            continue
        if child.tag == f"{_W}t":
            out.append(child.text or "")
        elif child.tag in (f"{_W}br", f"{_W}cr", f"{_W}tab"):
            out.append(" ")
        else:
            _docx_collect(child, out)


def _docx_heading_level(node) -> int:
    """只认 Heading1..3：和 md 的切分口径一致，更深的不再分段。"""
    style = node.find(f"{_W}pPr/{_W}pStyle")
    if style is None:
        return 0
    match = _HEADING_STYLE.match((style.get(f"{_W}val") or "").strip())
    if not match:
        return 0
    level = int(match.group(1))
    return level if 1 <= level <= 3 else 0


def _parse_docx(path: Path) -> list[SlideRecord]:
    """教案按标题切成"块"，一块当一"页"（页码就是块号）。

    一个标题都没有时按长度切——一份五千字教案整块丢进去，检索时"第三小节讲了
    什么"只能答个大概。
    """
    text = _docx_text(path)
    if not text.strip():
        return []
    sections = _markdown_sections(text)
    if len(sections) == 1 and not sections[0][0]:
        pieces = _split_text(sections[0][1], max_chars=900, overlap=80)
        sections = [(path.stem, piece) for piece in pieces]
    slides: list[SlideRecord] = []
    for index, (heading, content) in enumerate(sections, start=1):
        if not content.strip():
            continue          # 空块不要：教案里常有只有标题的空节
        slides.append(
            SlideRecord(
                index=len(slides) + 1,
                title=heading or path.stem,
                text=content,
                kind="docx",
                status="ready",
                show_index=len(slides) + 1,
            )
        )
    return slides


# ---------- 一份文件：读成页、切成片段、先探个头 ----------


def parse_document(path: Path) -> list[SlideRecord]:
    """把一份文件读成"页"。没有页概念的格式（md/txt/docx/html）按标题或长度切。

    当资料和当课本走同一个解析器：同一份文件不该出现两种读法。
    """
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix == ".pptx":
        return _parse_pptx(path)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix in (".html", ".htm"):
        return _markdown_slides(_html_text(path), path.stem)
    if suffix == ".txt":
        return _markdown_slides(_read_text(path), path.stem)
    return _parse_markdown(path)

def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _read_web_text(path: Path) -> str:
    """网页按自报的编码读：老中文页常是 GBK/GB2312，按 utf-8 硬读会变乱码。

    顺序：页面 meta 里自报的 → utf-8 → gb18030（GBK/GB2312 的超集）。
    """
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    head = data[:2048].decode("ascii", errors="ignore").lower()
    match = re.search(r"charset\s*=\s*[\"']?([\w-]+)", head)
    for enc in ([match.group(1)] if match else []) + ["utf-8", "gb18030"]:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _html_text(path: Path) -> str:
    """把网页正文抽出来：只留人看得见的字，标签、脚本、样式全扔掉。

    用标准库，不引第三方解析器——绿色版 exe 的体积和"双击就能跑"是硬约束。
    """
    from html.parser import HTMLParser

    dropped = {"script", "style", "noscript", "head", "svg", "template"}
    breaks = {
        "p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3",
        "h4", "h5", "h6", "section", "article", "blockquote", "pre", "table",
    }

    class Reader(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self.depth = 0          # 掉进被丢弃的标签里就别收字

        def handle_starttag(self, tag: str, attrs) -> None:
            if tag in dropped:
                self.depth += 1
            elif tag in breaks:
                self.parts.append("\n")

        def handle_endtag(self, tag: str) -> None:
            if tag in dropped:
                self.depth = max(0, self.depth - 1)
            elif tag in breaks:
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            if not self.depth and data.strip():
                self.parts.append(data.strip() + " ")

    reader = Reader()
    try:
        reader.feed(_read_web_text(path))
        reader.close()
    except Exception as exc:
        log(f"网页解析中断 {path.name}: {exc}")
    lines = [" ".join(line.split()) for line in "".join(reader.parts).splitlines()]
    return "\n".join(line for line in lines if line)


@dataclass(frozen=True)
class Probe:
    """探个头得到的三件事：多少页、大概多少字、像不像扫描版。

    拖入时只看这几页：老师拖一整个文件夹时逐页解析整本，会累加成几十秒，
    那是"自动备课"，违反老师"点了才开始读"的预期。
    """

    pages: int = 0
    chars: int = 0
    scanned: bool = False


def probe(path: Path) -> Probe:
    """一份文件的值不值得当课本。读不动的返回全零（当不了课本，仍可当资料）。"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _probe_pdf(path)
    if suffix == ".pptx":
        return _probe_pptx(path)
    if suffix == ".docx":
        return Probe(chars=len(_docx_text(path)))
    if suffix in (".html", ".htm"):
        return Probe(chars=len(_html_text(path)))
    if suffix in (".md", ".markdown", ".txt"):
        return Probe(chars=len(_read_text(path)))
    return Probe()


def _probe_pdf(path: Path) -> Probe:
    """头几页判扫描版；头尾各取几页里最密的那页外推全书。

    取最密而不是取平均：宁可高估。高估的后果是"这本不当课件、当资料"，
    低估的后果是"几十万字整本进 system"——两者代价差两个数量级。
    """
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(path))
    except Exception:
        return Probe()
    try:
        pages = len(doc)
        if pages <= 0:
            return Probe()
        head = list(range(min(SCAN_HEAD_PAGES, pages)))
        tail = list(range(max(0, pages - PROBE_PAGES), pages))
        sample = sorted(set(head + tail))
        widest = 0
        blank_head = 0
        for index in sample:
            text = _pdf_page_text(doc, index)
            if index in head and not text.strip():
                blank_head += 1
            widest = max(widest, len(text))
        # 不能只看前几页：不少正常 PDF 的封面、目录、章节扉页正好是图或空白，
        # 后面却有完整文字。头尾抽样里只要任何一页确实有字，就不当整本扫描版。
        scanned = (
            pages >= SCAN_MIN_PAGES
            and len(head) >= 3
            and blank_head / len(head) >= SCAN_PAGE_RATIO
            and widest <= 0
        )
        return Probe(pages=pages, chars=widest * pages, scanned=scanned)
    finally:
        doc.close()


def _probe_pptx(path: Path) -> Probe:
    """pptx 必须整份打开才能数页，装都装了，就顺手把字全数一遍（不复用切片，只数字数）。"""
    try:
        slides = _parse_pptx(path)
    except Exception:
        return Probe()
    chars = sum(len(item.title) + len(item.text) + len(item.notes) for item in slides)
    return Probe(pages=len(slides), chars=chars)


def _merge_pieces(pieces: list[str]) -> str:
    """把切片接回原文：相邻两片有 100 字重叠，不裁掉同一段就会念两遍。

    只认 30–100 字的重叠：切片就是按 100 字重叠切的，裁得比 100 多就是吃字；
    反复出现的短句（"好的。好的。"）只能匹配到几十字，宁可留一点重复也不能丢原文。
    """
    if not pieces:
        return ""
    merged = pieces[0]
    for piece in pieces[1:]:
        limit = min(len(merged), len(piece), 100)
        cut = next(
            (size for size in range(limit, 29, -1) if merged.endswith(piece[:size])),
            0,
        )
        merged += piece[cut:] if cut else f"\n\n{piece}"
    return merged


# ---------- 图片页：字都在图里，请看图模型抄一遍 ----------


def _default_vision(settings: Settings) -> Vision | None:
    """没配 Key 就不做看图；建不出客户端也当没有，不挡读课件。

    用哪个看图模型、由哪家来造，都问工厂；这家看不了图就跳过，不借别家顶上。
    """
    if not settings.has_brain_key:
        return None
    try:
        from .providers import build_vision

        return build_vision(settings)
    except Exception as exc:
        log(f"看图模型建不起来 {type(exc).__name__}: {exc}")
        return None


def _recache(cached: Lesson, cache_file: Path, digest: str) -> Lesson:
    """补完图说之后的重排：资料按原有清单还原，检索重切，再写回缓存。

    只补图、不动资料清单——重排用的 supplements 要从 `cached.sources` 认回来，
    路径按课件根目录还原，才和第一次读进来时一致。
    """
    base = Path(cached.root)
    if base.suffix.lower() in SUPPORTED_SUFFIXES:
        base = base.parent
    supplements: list[Path] = []
    for src in cached.sources:
        if src.get("role") != "supplement" or not src.get("name"):
            continue
        # 优先用当初读进来时记下的原始路径：整理/改名文件夹后，跨目录的资料
        # 按 base/name 拼是找不到的（D11）。
        stored = str(src.get("path") or "").strip()
        supplements.append(Path(stored) if stored else base / str(src.get("name")))
    cached.chunks = _build_chunks(
        cached.slides,
        [item for item in supplements if item.exists()],
        cached.warnings,
    )
    _write_cache(cache_file, digest, cached)
    return cached


def _enrich_cached_lesson(
    cached: Lesson,
    main: Path,
    vision: Vision,
    on_status: Callable[[str], None] | None,
    cache_file: Path,
    digest: str,
) -> Lesson:
    """给旧缓存的图片页补看图，重建检索，写回缓存。

    一页都没读出来就原样还回去——补读失败不该让老师连课件都读不了。
    """
    try:
        # _read_image_slides 是原地改页对象的，读前先把状态记下来才知道变没变
        before = {slide.index: slide.status for slide in cached.slides}
        slides = _read_image_slides(main, cached.slides, vision, on_status)
        if all(before.get(slide.index) == slide.status for slide in slides):
            return cached
        cached.slides = slides
        return _recache(cached, cache_file, digest)
    except Exception as exc:
        log(f"缓存课件补看图失败 {type(exc).__name__}: {exc}")
        return cached


def _enrich_scanned_lesson(
    cached: Lesson,
    main: Path,
    vision: Vision,
    on_status: Callable[[str], None] | None,
    cache_file: Path,
    digest: str,
) -> Lesson:
    """旧缓存里没有图说：补扫一遍整页图，写回缓存。

    老师打开“识别课件图片”后，同一份课件会命中旧缓存；不补扫就永远看不到
    变化——这正是“开了开关、重启程序，还是同一份旧答案”的由来。

    `image_scanned` 无论读没读出字都要落盘：导不出图的机器上每挂载一次就试一次
    整页导出，一样是白等（D3）。
    """
    try:
        want = [slide.index for slide in cached.slides]
        images = _export_pages(main, want)
        if not images:
            _warn(cached.warnings, "整页导不出图，只按课件文字备课")
            cached.image_scanned = True
            return _recache(cached, cache_file, digest)
        _read_page_images(
            cached.slides, images, vision, on_status, cached.warnings, expected=want
        )
        cached.image_scanned = True
        return _recache(cached, cache_file, digest)
    except Exception as exc:
        log(f"缓存课件补图失败 {type(exc).__name__}: {exc}")
        return cached


def _iter_pictures(shapes) -> object:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        try:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from _iter_pictures(shape.shapes)
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                yield shape
        except Exception:
            continue


def _pptx_slide_images(path: Path, want: set[int]) -> dict[int, list[bytes]]:
    """把指定页里"够大"的嵌入图片抠出来喂看图模型。

    小图标、装饰条不是内容（面积不到页面 8% 的跳过）；只认 jpeg/png/webp，
    老课件里的 emf/wmf 矢量图看图模型不认，跳过。一页最多带三张。
    """
    from pptx import Presentation

    out: dict[int, list[bytes]] = {}
    try:
        prs = Presentation(str(path))
    except Exception:
        return out
    page_area = (prs.slide_width or 0) * (prs.slide_height or 0)
    # 按张号（含隐藏页）编号：PowerPoint 导页、编辑页脚都认这个号
    for index, slide in enumerate(prs.slides, start=1):
        if index not in want:
            continue
        blobs: list[bytes] = []
        for shape in _iter_pictures(slide.shapes):
            try:
                image = shape.image
                if image.ext.lower() not in ("jpg", "jpeg", "png", "webp"):
                    continue
                if page_area and (shape.width * shape.height) < page_area * 0.08:
                    continue
                blob = image.blob
                if len(blob) > 5 * 1024 * 1024:
                    continue
                blobs.append(blob)
            except Exception:
                continue
        if blobs:
            out[index] = blobs[:3]
    return out


def _render_pdf_page(path: Path, index: int) -> bytes | None:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[index]
        try:
            scale = 1600 / page.get_width()
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        doc.close()
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _read_image_slides(
    main: Path,
    slides: list[SlideRecord],
    vision: Vision,
    on_status: Callable[[str], None] | None,
) -> list[SlideRecord]:
    """图片页 / 扫描页请看图模型抄字，抄到的写回这一页，当作它的正文。

    任何一页失败都只跳过那一页（保持原状态），课照常能上；全在课前一次做完，
    识别结果随课件缓存，第二次读同一份课件不再花钱。
    """
    targets = {
        slide.index: slide
        for slide in slides
        if slide.status == "image_only"
        or (slide.kind == "page" and slide.image_status == "pending")
    }
    if not targets:
        return slides

    if main.suffix.lower() == ".pdf":
        images: dict[int, list[bytes]] = {}
        for index in targets:
            try:
                rendered = _render_pdf_page(main, index - 1)
            except Exception as exc:
                log(f"第 {index} 页渲染失败 {type(exc).__name__}: {exc}")
                rendered = None
            if rendered:
                images[index] = [rendered]
    else:
        images = _pptx_slide_images(main, set(targets))

    jobs = [targets[index] for index in sorted(images)]
    if not jobs:
        for slide in targets.values():
            slide.image_status = "unavailable"
        return slides

    def report(done: int) -> None:
        if on_status is not None:
            on_status(f"看图读字：{done} / {len(jobs)} 页")

    report(0)

    async def runner() -> None:
        semaphore = asyncio.Semaphore(3)
        done_box = [0]

        async def one(slide: SlideRecord) -> None:
            async with semaphore:
                try:
                    texts: list[str] = []
                    for blob in images[slide.index]:
                        text = await vision.read(blob)
                        if text.strip():
                            texts.append(text.strip())
                    if texts:
                        slide.text = "\n".join(texts)
                        slide.status = "ready"
                        slide.image_status = "ready"
                    else:
                        slide.image_status = "unavailable"
                except Exception as exc:
                    slide.image_status = "unavailable"
                    log(f"看图失败 第 {slide.index} 页 {type(exc).__name__}: {exc}")
                done_box[0] += 1
                report(done_box[0])

        await asyncio.gather(*(one(slide) for slide in jobs))

    asyncio.run(runner())
    still = sum(1 for slide in jobs if slide.status != "ready")
    if still and on_status is not None:
        on_status(f"有 {still} 页看图没读出来，这几页暂时答不上")
    return slides


def _scan_all_pages(
    main: Path,
    slides: list[SlideRecord],
    vision: Vision,
    on_status: Callable[[str], None] | None,
    warnings: list[str],
) -> list[SlideRecord]:
    """开了“识别课件图片”：每页整页导出，送看图模型读一遍，不做任何挑拣。

    PPTX 里的图有无数种贴法——嵌进页面的、设成背景的、链到外面文件的、
    SVG 矢量图。从文件结构里挨个抠永远有漏（实测整页风景图连 image 都读不出来），
    所以整页导出：让 PowerPoint/WPS 按老师看到的样子画一遍，模型看到的就是屏幕。

    导不出来（没装 Office、文件被占用）退回旧办法，只补空白页，课照上。
    """
    want = [slide.index for slide in slides]
    images = _export_pages(main, want)
    if not images:
        _warn(warnings, "整页导不出图，只按课件文字备课")
        return _read_image_slides(main, slides, vision, on_status)
    _read_page_images(slides, images, vision, on_status, warnings, expected=want)
    return slides


def _export_pages(main: Path, want: list[int]) -> dict[int, bytes]:
    """整页导出成 PNG：PPTX 问 PowerPoint/WPS 要，PDF 自己渲染。"""
    suffix = main.suffix.lower()
    out: dict[int, bytes] = {}
    if suffix == ".pdf":
        for index in want:
            try:
                png = _render_pdf_page(main, index - 1)
            except Exception as exc:
                log(f"第 {index} 页渲染失败 {type(exc).__name__}: {exc}")
                continue
            if png:
                out[index] = png
        return out
    if suffix != ".pptx":
        return out
    from . import slideshot

    with (
        tempfile.TemporaryDirectory(prefix="dh-scan-") as tmp,
        slideshot.SlideShooter(main, width=1280) as shooter,
    ):
        if not shooter.ok:
            log("整页导出不可用，退回抽嵌入图")
            return out
        for index in want:
            path = Path(tmp) / f"{index:03d}.png"
            if shooter.export(index, path):
                out[index] = path.read_bytes()
            else:
                log(f"第 {index} 页整页导出失败")
    return out


def _main_source(lesson: Lesson) -> Path | None:
    """这一课能跟页的那份文件：优先 sources 里的 main，再看 pdf_path/root。"""
    for item in lesson.sources:
        if item.get("role") == "main" and item.get("path"):
            return Path(str(item["path"]))
    if lesson.pdf_path:
        return Path(lesson.pdf_path)
    root = Path(str(lesson.root))
    if root.is_file() and root.suffix.lower() in SUPPORTED_SUFFIXES:
        return root
    for item in lesson.sources:
        path = Path(str(item.get("path") or ""))
        if path.suffix.lower() in (".pptx", ".pdf") and path.exists():
            return path
    return None


async def read_page_image(
    lesson: Lesson, page: int, settings: Settings, vision: Vision | None = None,
) -> bool:
    """问到了才读：只读当前这一页，读完写回内存里的 `SlideRecord`。

    先整页渲染（能拿到背景/组合/链接图），渲染不出来再抽嵌入图；
    都没有或没 Key，就标 `unavailable`，绝不让上层把"没读"当成读过。
    """
    slide = next((item for item in lesson.slides if item.index == page), None)
    if slide is None:
        return False
    if slide.image_status == "ready" and (slide.image_text or slide.text):
        return True
    main = _main_source(lesson)
    if main is None:
        slide.image_status = "none"
        return False
    reader = vision or _default_vision(settings)
    if reader is None:
        # 没配 Key 也保持 unavailable：上层要据此说“这页图我看不到”，
        # 不能把纯图片页当成“本来就没有图”。这里不发任何网络请求。
        slide.image_status = "unavailable"
        return False
    try:
        images = await asyncio.to_thread(_export_pages, main, [page])
        if not images and main.suffix.lower() == ".pptx":
            images = await asyncio.to_thread(_pptx_slide_images, main, {page})
        value = images.get(page)
        if isinstance(value, (bytes, bytearray)):
            blob = bytes(value)
        else:
            blob = (value or [None])[0]
        if not blob:
            slide.image_status = "unavailable"
            return False
        text = (await reader.read(blob)).strip()
        if text:
            slide.image_text = text
            slide.image_status = "ready"
            slide.status = "ready"
            _persist_lesson(lesson)
            return True
    except Exception as exc:
        log(f"当前页看图失败 第 {page} 页 {type(exc).__name__}: {exc}")
    slide.image_status = "unavailable"
    return False


def _read_page_images(
    slides: list[SlideRecord],
    images: dict[int, bytes],
    vision: Vision,
    on_status: Callable[[str], None] | None,
    warnings: list[str] | None = None,
    expected: list[int] | None = None,
) -> None:
    """逐页看图读字，写进 image_text。任何一页失败只跳过那一页，课照上。

    失败要落到 `warnings` 里、跟着课件缓存走：只写日志等于老师永远不知道
    哪几页答不上，课堂上才发现就晚了。
    """
    targets = [slide for slide in slides if slide.index in images]
    failed: list[int] = []
    if not targets:
        return

    def report(done: int) -> None:
        if on_status is not None:
            on_status(f"看图读字：{done} / {len(targets)} 页")

    report(0)

    async def runner() -> None:
        semaphore = asyncio.Semaphore(3)
        done_box = [0]

        async def one(slide: SlideRecord) -> None:
            async with semaphore:
                try:
                    text = await vision.read(images[slide.index])
                    if text.strip():
                        slide.image_text = text.strip()
                        slide.status = "ready"
                        slide.image_status = "ready"
                    else:
                        failed.append(slide.index)
                        slide.image_status = "unavailable"
                except Exception as exc:
                    failed.append(slide.index)
                    slide.image_status = "unavailable"
                    log(f"看图失败 第 {slide.index} 页 {type(exc).__name__}: {exc}")
                done_box[0] += 1
                report(done_box[0])

        await asyncio.gather(*(one(slide) for slide in targets))

    asyncio.run(runner())

    missing = [index for index in (expected or []) if index not in images]
    missed = sorted(set(failed) | set(missing))
    if missed and warnings is not None:
        _warn(warnings, f"第 {_page_numbers(missed)} 页图片没读出，这几页暂时答不上")


def _warn(warnings: list[str], text: str) -> None:
    """同一句提醒只记一次：缓存补扫会反复走这里，不去重就攒一串重复。"""
    if text not in warnings:
        warnings.append(text)


def _page_numbers(pages: list[int]) -> str:
    """把页号写成「12、23」；太多只列前五个，免得一句话写不完。"""
    if len(pages) <= 5:
        return "、".join(str(page) for page in pages)
    return "、".join(str(page) for page in pages[:5]) + f" 等 {len(pages)}"


_MEDIA_LINE_RE = re.compile(r"^\s*(?:!\[[^\]]*\]\([^)]*\)|https?://\S+)\s*$")


def _strip_media_refs(text: str) -> str:
    """去掉整行的图片占位和裸 URL：它们对回答没用，还会白占上下文。"""
    return "\n".join(
        line for line in text.splitlines() if not _MEDIA_LINE_RE.match(line)
    )


def _split_text(text: str, max_chars: int = 700, overlap: int = 100) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            boundary = -1
            for separator in ("\n\n", "\n", "。", "；", "！", "？", ". ", "; "):
                position = text.rfind(separator, start + max_chars // 2, end)
                if position > boundary:
                    boundary = position + len(separator)
            if boundary > start:
                end = boundary
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _build_chunks(
    slides: list[SlideRecord], supplements: list[Path], warnings: list[str],
    main_file: str = "",
) -> list[ChunkRecord]:
    chunks: list[ChunkRecord] = []
    next_id = 1
    main_file_stem = Path(main_file).stem if main_file else None

    for slide in slides:
        # 标题就是文件名＝没有真标题（无标题 docx / md 都这样）：别当章名（审查问题 9）
        heading = "" if slide.title == main_file_stem else (slide.title or f"第 {slide.index} 张")
        body = "\n".join(
            part for part in (slide.title, slide.text, slide.image_text) if part
        ).strip()
        for piece in _split_text(body):
            chunks.append(
                ChunkRecord(
                    id=next_id,
                    page=slide.index,
                    source=f"主课件第 {slide.index} 张",
                    text=piece,
                    heading=heading,
                    kind="slide" if slide.kind == "slide" else slide.kind,
                    file=main_file,
                )
            )
            next_id += 1
        if slide.notes:
            for piece in _split_text(slide.notes):
                chunks.append(
                    ChunkRecord(
                        id=next_id,
                        page=slide.index,
                        source=f"主课件第 {slide.index} 张备注",
                        text=piece,
                        heading=heading,
                        kind="note",
                        file=main_file,
                    )
                )
                next_id += 1

    for supplement in supplements:
        try:
            items = parse_document(supplement)
        except Exception as exc:
            log(f"补充资料解析失败 {supplement.name}: {type(exc).__name__}: {exc}")
            # 界面上看到的必须是人话：老师分不清“这份坏了”和“这份本来就是空的”
            warnings.append(f"《{supplement.stem}》打不开，可能加密或损坏")
            continue

        if (
            supplement.suffix.lower() == ".pdf"
            and items
            and not any((item.title or item.text or "").strip() for item in items)
        ):
            _warn(
                warnings,
                f"《{supplement.stem}》主要是图片且没有可读文字："
                "点它的标签切为当前后按页读图，或打开「图片识别」重新备课",
            )

        for item in items:
            body = "\n".join(part for part in (item.title, item.text) if part).strip()
            body = _strip_media_refs(body)
            for piece in _split_text(body):
                chunks.append(
                    ChunkRecord(
                        id=next_id,
                        page=None,
                        source=supplement.name,
                        text=piece,
                        # 标题就是文件名＝没有真标题、文件名顶的：别把它当章名，
                        # 不然扩章会把整份从头装进提示词（审查问题 9）
                        heading=item.title if (item.title and item.title != supplement.stem) else "",
                        kind="supplement",
                        file=supplement.name,
                    )
                )
                next_id += 1

    return chunks


CACHE_VERSION = 5   # 5：页记录带媒体/图表标记；旧缓存重建
LESSON_CACHE_KEEP = 40   # 课件缓存最多留这么多份，多出来的按最久没用淘汰（N6）


def _prune_lesson_cache() -> None:
    """data/lessons 只增不删会越攒越大：只留最近写过的若干份（删了会自动重读，N6）。"""
    base = lessons_dir()
    try:
        folders = [item for item in base.iterdir() if item.is_dir()]
    except OSError:
        return

    def stamp(folder: Path) -> float:
        try:
            return (folder / "lesson.json").stat().st_mtime
        except OSError:
            return 0.0

    folders.sort(key=stamp, reverse=True)
    for old in folders[LESSON_CACHE_KEEP:]:
        shutil.rmtree(old, ignore_errors=True)


def _write_cache(cache_file: Path, digest: str, lesson: Lesson) -> None:
    payload = {
        "version": CACHE_VERSION,
        "source_hash": digest,
        "lesson": lesson.to_dict(),
    }
    temporary = cache_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, cache_file)
    _prune_lesson_cache()


def _persist_lesson(lesson: Lesson) -> None:
    """把内存里的更新写回课件缓存（按需看图读到的结果），没缓存文件就跳过（N3）。"""
    cache_file = lessons_dir() / lesson.lesson_id / "lesson.json"
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
        digest = str(payload.get("source_hash") or "")
    except (OSError, ValueError):
        return
    if digest:
        _write_cache(cache_file, digest, lesson)


def slide_query(slide: SlideRecord) -> str:
    """这一页拿去检索的文字：标题、正文、图片里抄出来的字，缺哪个跳哪个。

    图片页常常没有正文，字是看图模型抄进 image_text 的；不带它，扫描版课件
    去书里、资料里一句都捞不到。
    """
    return "\n".join(part for part in (slide.title, slide.text, slide.image_text) if part).strip()


def page_text(lesson: Lesson, index: int) -> str:
    for slide in lesson.slides:
        if slide.index == index:
            return "\n".join(
                part for part in (slide.title, slide.text, slide.image_text) if part
            )
    return ""
