"""备课：把一整节课读成一份按页对好的笔记，交回给这一摊文件（`session.Session`）。

上课时只取“这一页”的那段笔记塞进提示词，不把整份资料倒给模型：
一课十万字全塞进去既超长，又让它分不清哪句属于屏幕上这一页。

**笔记不落盘**（D13 退出即清 / D20 只认现在摊着哪些文件）：它是这批文件的
派生物，重新备一遍就有的东西。存成文件迟早和桌面这一摊对不上——老师移走一份，
磁盘上那本还写着它。所以它只活在 `Session` 里，跟着文件走，文件没了跟着没。

**笔记 = AI 实际拿到的**（2026-11-01 拍板合成一套）：每页挂的段落直接来自
漏斗（`funnel.build`）的最终选段，不再自己按第二套规则捞一遍——笔记是
上下文的视图，老师看到什么，模型就读到什么。老师备注是课件自带的，照挂。
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import funnel
from .config import Settings, log
from .lesson import LessonError, SlideRecord, load_lesson

PAGE_NOTE_CHARS = 600   # 一页笔记的上限：再多就会把当前页原文挤出去

Progress = Callable[[int, int], None]
CancelledCheck = Callable[[], bool]


class PrepError(RuntimeError):
    pass


class PrepCancelled(RuntimeError):
    """老师点了取消：半成品直接丢掉，这一摊一个字都不记。"""


@dataclass
class PrepNote:
    folder: str
    title: str
    main_file: str
    page_count: int
    supplement_count: int
    pages: dict[int, str]
    sources: list[dict] = field(default_factory=list)
    created: float = 0.0
    # 备课时的提醒（哪几页图没读出、哪份资料读不动）。存进笔记是因为卡片上的
    # 提示只闪四秒：老师当时没看见，回头打开笔记还能查到。
    warnings: list[str] = field(default_factory=list)
    # 整份全文进了上下文的资料名（L1 小份）。它们不挂到某一页的笔记上，
    # 但在笔记开头列个单子，免得老师翻遍笔记找不到"它到底读没读我的学案"。
    full_texts: list[str] = field(default_factory=list)
    # 这份的「第 N 页」是不是真页码：pptx 的张、pdf 的页是真页码；docx / md / html
    # 是按标题或长度切出来的块，块号只是序号。笔记自己记着，`headline()` 不用
    # 调用方每次都想起来传（2026-12-21 审核 P2-1：备课框那条消息漏传，仍说「页」）。
    real_pages: bool = True

    def page_note(self, page: int) -> str:
        return self.pages.get(page, "")

    def headline(self, real_pages: bool | None = None) -> str:
        if not self.page_count:
            return f"没有页码可跟 · 材料 {self.supplement_count} 份"
        known = self.real_pages if real_pages is None else real_pages
        unit = "页" if known else "节（没有真页码）"
        return f"《{self.title}》 {self.page_count} {unit} · 材料 {self.supplement_count} 份"


def same_file(left: str | Path, right: str | Path) -> bool:
    """两个路径是不是同一个文件。

    同一份课件有时是短路径（`FZZ198~1.NOV`），有时是长路径；字符串比不了，
    交给系统按文件身份认。文件不在了就退回大小写不敏感的绝对路径比较。
    """
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return _key(left) == _key(right)


def resolve_target(path: str | Path) -> tuple[Path, Path | None]:
    """老师选的是文件夹还是文件，都归到“这一课的文件夹 + 主讲件”。"""
    target = Path(path).expanduser()
    if target.is_file():
        return target.parent, target
    return target, None


def prepare(
    path: str | Path,
    *,
    progress: Progress | None = None,
    files: list[str | Path] | None = None,
    cancelled: CancelledCheck | None = None,
    settings: Settings | None = None,
    no_deck: bool = False,
    summarize: funnel.Summarizer | None = None,
) -> PrepNote:
    """读一整节课：主讲件 + 所有补充资料，按页对好，交回这份笔记。

    `files` 是老师拖进框里的资料清单：给了就只读这几份，不再扫整个文件夹。
    `cancelled` 每读完一页问一次：老师点了取消就抛 `PrepCancelled`，
    半成品直接丢，这一摊什么都不记。
    `settings` 是正在跑的那份配置：看图开关和各模型位都在里面，不传就落回出厂默认。
    `no_deck` 表示这一课明确不要课本（老师移除了当前课件，或者只剩资料）：
    即使清单里还有够格的文件也不自动挑一份。
    `summarize` 给大文件摘「每章一句话」的钩子（备课期才传，D23）。
    """

    def check() -> None:
        if cancelled is not None and cancelled():
            raise PrepCancelled("备课已取消")

    folder, main_file = resolve_target(path)

    def watch_status(message: str) -> None:
        # 拆课件（解析 pptx / 看图片）比逐页对口慢得多，那一段也得能停下
        check()

    check()
    try:
        lesson = load_lesson(
            folder, main_file=main_file, files=files, on_status=watch_status,
            settings=settings, allow_main=not no_deck,
        )
    except PrepCancelled:
        log("备课取消 已读 0 页")
        raise
    except LessonError as exc:
        raise PrepError(str(exc)) from exc
    except Exception as exc:
        # 界面上只说"这份打不开"；真实异常留给日志，别原样糊到备课框里
        log(f"读课件失败 {type(exc).__name__}: {exc}")
        raise PrepError("这份课件打不开，可能没拷全或者已经损坏") from exc

    if not lesson.slides and not any(chunk.text.strip() for chunk in lesson.chunks):
        # 一份课件都没有、资料也一个字读不出：这才是真的没东西可备。
        # 只剩资料（这课本来就没课件）是正常用法，
        # 那时候照样备课——上课提问时按问题从资料里捞。
        broken = next((item for item in lesson.warnings if "打不开" in item), "")
        raise PrepError(broken or "资料里没找到能读的文字")

    supplements = [item for item in lesson.sources if item.get("role") == "supplement"]
    # 笔记 = AI 实际拿到的：段落直接取自漏斗的最终选段，不再按第二套规则捞一遍。
    # 漏斗这边也顺手把分档结果留在进程内缓存（funnel._PEELS，不落盘），紧接着建问答时命中，等于没多花时间。
    try:
        layout = funnel.build(
            lesson,
            settings=settings,
            progress=progress,
            check=lambda: cancelled is not None and cancelled(),
            summarize=summarize,
        )
    except funnel.Cancelled:
        log("备课取消")
        raise PrepCancelled("备课已取消") from None

    pages: dict[int, str] = {}
    for slide in lesson.slides:
        note = _page_note(slide, layout.pages.get(slide.index, []))
        if note:
            pages[slide.index] = note

    if not pages and lesson.slides:
        # 只拖一份主讲件（没拖补充资料）是最常见的用法：这一课照样能答，
        # 因为每页原文在回答时直接取自课件，笔记只是"补充资料挂到哪一页"。
        # 早先这里一律当失败，结果老师把课件拖进去就得到"读不出字"，
        # 最常见的动作反而用不了。只有整份课件一个字都读不出才算真失败。
        readable = any(
            (slide.title or slide.text or slide.notes or "").strip()
            for slide in lesson.slides
        )
        if not readable:
            raise PrepError("资料里没找到能读的文字")

    # 真正的课本以 `load_lesson` 挑出来的为准：老师拖进来的那份可能读不出字，
    # 这时它只是资料，"这一课的课本"就是没有。上课时靠它跟正在放映的文件对上号。
    # 无课本时 main_file 留空——绝不能拿文件夹冒充课件（那会让标签、清单落错地方）。
    picked = next((item for item in lesson.sources if item.get("role") == "main"), None)
    if picked is not None:
        main = Path(picked.get("path") or folder / str(picked.get("name") or ""))
    else:
        main = None

    note = PrepNote(
        folder=str(folder),
        # 课名用文件名，不用 PPT 里第一页的标题：“第 1 页”当课名没法跟屏幕对号
        title=Path(main).stem if main is not None else (lesson.title or folder.name),
        main_file=str(main) if main is not None else "",
        page_count=lesson.page_count,
        supplement_count=len(supplements),
        pages=pages,
        sources=lesson.sources,
        created=time.time(),
        warnings=list(lesson.warnings),
        full_texts=layout.full_texts,
        real_pages=lesson.has_real_pages,
    )
    if not note.page_count:
        log(f"备课完成 {note.title} · 没有课件，资料 {note.supplement_count} 份")
    elif note.supplement_count:
        log(f"备课完成 {note.title} {note.page_count} 页 资料 {note.supplement_count} 份")
    else:
        log(f"备课完成 {note.title} {note.page_count} 页 · 只挂了主讲件（没拖补充资料）")
    return note


# ---------- 内部 ----------


def _page_note(slide: SlideRecord, pieces: list[tuple[str, str]]) -> str:
    """一页的笔记 = 老师备注 + 漏斗给这一页选的段落（(资料名, 段落)）。

    段落不再这里现捞——它们就是进上下文的那几段（`funnel.Layout.pages`），
    笔记只做拼装和截断，保证"老师看到的 = 模型读到的"。
    """
    parts: list[str] = []
    if slide.notes.strip():
        parts.append(f"老师备注：{slide.notes.strip()}")
    parts.extend(f"[{name}] {text}" for name, text in pieces)
    return "\n".join(parts)[:PAGE_NOTE_CHARS].strip()


def _key(path: str | Path) -> str:
    """文件不在时的退路：大小写不敏感的绝对路径。"""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return str(path)
