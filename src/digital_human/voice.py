"""桌宠的“听”和“说”：按住说话 → 转文字 → 带着当前页码提问 → 出声。

复用的是网页版那套管线（asr / llm / tts / Orchestrator），只是把结果从“推给网页”
换成“推给桌宠窗口”：说话的音频交给 AudioPlayer，状态交给 emit 回调。
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, wait
from pathlib import Path
from typing import Any

from . import commands, prep
from .audio import AudioPlayer, AudioRecorder
from .config import Settings, log
from .lesson import Lesson, LessonError, load_lesson, read_page_image
from .live_asr import LiveAsr
from .orchestrator import HISTORY_TURNS, TONES, Orchestrator
from .providers import build_embedder, build_providers
from .providers.base import ProviderError

MIN_BYTES = 16000 * 2 // 4  # 至少 0.25 秒，太短就当误触
FINAL_GRACE_S = 0.25        # 松手后等服务端补标点的宽限，超时就用中间结果起跑
MIN_QUESTION_CHARS = 4      # 中间结果短于这个字数的，不敢拿它去问模型
READY_NOTICE_S = 8.0        # "已备好…捞了多少字"这句要读得完
READY_NOTICE_LIMIT = 80       # 「已备好…；有几份只看了目录」两句拼得下
# 挂载时算坐标最多等这么久（一份大部头几百段、几十次请求）。超了就退回按字找，
# 绝不因为一份大文件让整批问不了（D24 第三条）。
VECTOR_TIMEOUT_S = 60.0
# 大文件摘「每章一句话」总耗时最多等这么久；超了没做完的那几批留空，
# 备课继续（D24：不许卡住整批）。
SUMMARY_TIMEOUT_S = 90.0
# 一次模型请求最多带多少章：几百章塞一回必被截断、行数对不上整份白做（审查问题 7）。
SUMMARY_BATCH = 40
# 临时读不成（文件被占用、U 盘抖一下、网络盘超时）过这么久再试一次；
# 解析层明说「读不了」的（老格式 .ppt、损坏、加密）是事实，不重试。
FAILED_RETRY_S = 30.0


async def resolve_question(
    live: LiveAsr, *, grace_s: float = FINAL_GRACE_S, min_chars: int = MIN_QUESTION_CHARS
) -> str:
    """松手后拿到要问的那句话，尽量不让人干等。

    最终识别结果要等一秒多，等不起。但中间结果在松手后约四分之一秒就会补完
    尾巴和标点（2026-10-25 实测：0ms 时缺最后一个词、甚至有错字未修正；
    150ms 时 4/5 完整；250ms 时 5/5——宽限 0.25 秒就是照这条曲线定的，别随意缩短）。
    所以先给最终结果 0.25 秒宽限：等到了就用它；等不到就用此刻已完整的中间结果起跑，
    只有中间结果短得没法用时才老实等下去。
    """
    final = asyncio.ensure_future(live.finish())
    try:
        return await asyncio.wait_for(asyncio.shield(final), timeout=grace_s)
    except TimeoutError:
        eager = live.latest().strip()
        if len(eager) < min_chars:
            return await final
        log(f"中间结果先起跑：{eager}")
        final.add_done_callback(lambda done: _compare_final(done, eager))
        return eager


def _compare_final(done: asyncio.Future[str], eager: str) -> None:
    """中间结果和最终结果差多少，记一笔——这份数据决定宽限还能不能再缩短。"""
    try:
        real = done.result().strip()
    except Exception:
        return
    if real and real != eager:
        log(f"中间结果与最终不同：{eager!r} → {real!r}")


def _size_of(lesson: Lesson) -> str:
    """这份课件有多大：真页码说「页」，按章节切的说「节」——docx 的「第 N 页」是编的（审查问题 22）。"""
    count = lesson.page_count
    real_pages = getattr(lesson, "has_real_pages", True)
    return f"共 {count} 页" if real_pages else f"共 {count} 节（没有真页码）"


def _ready_message(
    note: prep.PrepNote | None, lesson: Lesson, orchestrator: Orchestrator | None,
    *, pool: prep.PrepNote | None = None,
) -> str:
    """备课完那一句：用了什么当课件、从资料里捞了多少。一句话，不造面板。

    `pool` 有而 `note` 没有：备课时主讲件是另一份，现在挂的是摊里别的文件。
    整摊照用，只是页笔记不跟过来——实话实说，别报成「已备好」另一份。
    """
    if pool is not None and note is None:
        kept = f"桌上 {len(lesson.sources)} 份都在"
        head = f"{kept} · {_size_of(lesson)}" if lesson.page_count else f"{kept}，按资料答"
    elif note is not None:
        head = f"已备好：{note.headline(real_pages=getattr(lesson, 'has_real_pages', True))}"
    elif lesson.page_count:
        head = f"这一课没备课 · {_size_of(lesson)}"
    else:
        head = "已备好：这一课没有课件，按资料答"
    tail = orchestrator.material_note if orchestrator is not None else ""
    return head + (f"；{tail}" if tail else "")


GENERAL_LESSON_ID = "__general__"


def _general_lesson() -> Lesson:
    """没有课件时的空壳：不是假课件，只是让问答照常跑起来。

    slides 为空是关键——orchestrator 靠它判断"现在没课件，别猜页码"；
    lesson_id 单独占一个，资料缓存不会跟任何真课件撞。
    """
    return Lesson(
        lesson_id=GENERAL_LESSON_ID,
        title="通用模式",
        root="",
        pdf_path=None,
        mode="text",
        slides=[],
        chunks=[],
        sources=[],
    )


class PetVoice:
    def __init__(
        self, settings: Settings, emit: Callable[[dict[str, Any]], None],
        *, gate: Callable[[], str | None] | None = None,
        current: Callable[[], str | None] | None = None,
        note_for: Callable[[str | None], prep.PrepNote | None] | None = None,
        materials: Callable[[], tuple[str, ...]] | None = None,
        failed_notice: Callable[[], str] | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> None:
        self.settings = settings
        self.emit = emit
        self._gate = gate
        # 当前这份读不上、但提问放行时该提醒的那句（没有就空串）
        self._failed_notice = failed_notice or (lambda: "")
        # 换 Key / 音色重建语音时，上一段的对话记录要带过来：老师改个音量保存，
        # 它就忘了刚才聊了什么（审查问题 25）
        self._carried_history: list[dict[str, str]] = list(history or [])
        self._current = current or (lambda: None)
        # 笔记只活在 `Session` 里（这一摊文件的派生物）：读文件这层想知道某份
        # 备过没有，就来问它，自己不存第二本账。
        self._note_for = note_for or (lambda _path: None)
        # 桌上摊着哪些资料：没备过课时也要把桌上的都带上，不能只啃正在开的那一份（B7）
        self._materials = materials or (lambda: ())
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="pet-loop", daemon=True).start()

        asr, llm, tts = build_providers(settings)
        self._asr = asr
        self._llm = llm
        self._tts = tts
        # 坐标服务单独一位，和脑子解耦（D30/D31）：脑子那家没有就借另一家已有的 Key，
        # 借不到就是 None——翻书退回按字找，课照上。
        self._embed = build_embedder(settings)
        self.player = AudioPlayer(settings.output_sample_rate, self._on_audio_event)
        # 每 30 毫秒把麦克风这一块转给当前的识别会话：按住说的每一刻都在识别，
        # 松手时才不用把整段音频重新传一遍。
        self.recorder = AudioRecorder(settings.input_sample_rate, on_audio=self._on_mic_frame)

        self._lesson: Lesson | None = None
        # `_load_target` / `_loaded` 只是加载器自己的进度：想读哪份、读进了哪份。
        # "这一课讲的是哪份"由 `session.Session` 回答，别处别拿这两个字段当答案。
        self._loaded: str | None = None
        self._load_target: str | None = None
        self._loading = False
        # 每次作废挂载就翻新：旧加载线程回来发现 epoch 变了，安静退出
        self._load_epoch = 0
        self._preparing = False
        self._prep_cancel: threading.Event | None = None
        self._recording = False
        self._live: LiveAsr | None = None
        self._audio_seen = False
        self._turn_done = False
        self._spoken_chars = 0        # 上一轮口播了多少字：字幕用它校准语速
        self._future = None
        self._vector_future = None     # 后台预计算坐标的任务：新一轮或退出时取消旧的
        # 命令回执（speak）是独立小任务：按麦/新提问/命令来了要能把它连同队列一起停掉（D14）
        self._say_future = None
        self._say_serial = 0
        # 新问题一来就把这两个记号翻新：上一轮的残音和残句不能再接到这一轮上
        self._turn_id: int | None = None
        self._ask_serial = 0
        # 这一轮为什么被取消：(轮次序号, 原因)。界面线程先写、再 cancel，
        # `Future.cancel()` 不接受参数，原因只能走这条侧信道（见方案 §3.3）。
        self._cancel_reason: tuple[int, str] | None = None
        self._orchestrator: Orchestrator | None = None
        self._note: prep.PrepNote | None = None
        self._suppress_ready_warnings: set[str] = set()
        # 上次读进来的是哪份、什么版本：文件 + 页笔记的 created
        self._loaded_stamp: tuple[int, int, float] | None = None
        # 同一份文件要重读（force 或内容变了）：等新对象建好再换，不先清空
        self._reload = False
        # 读不上的那份（路径 + 当时 stamp + 是不是事实 + 什么时候记的）：同一份再来
        # 不重读、不再弹错。放映老格式 .ppt 时每翻一页都会报一次「课件读不了」，
        # 就是没记这个（审查问题 6）。临时读不成的那条会过期重试（审核 P2-3）。
        self._failed: tuple[str, tuple[int, int, float] | None, bool, float] | None = None
        self._warmed: int = 0            # 已经热过哪一份问答（用 id 认，换课件就变）
        self._asked = False              # 老师问过没有：问过就别再弹"准备好了"
        # 一开机就能开口：没课件时挂一份空壳课件，靠档案和模型自己的知识答。
        # 不能等老师选了课件才允许说话——"没课件也能问一句"是这个产品的基本礼貌。
        self._orchestrator = self._build_orchestrator(_general_lesson(), None)

    # ---------- 对外 ----------

    @property
    def lesson(self) -> Lesson | None:
        """现在挂着的这份课件。"""
        return self._lesson

    @property
    def load_epoch(self) -> int:
        """当前挂载代次：detach 后递增，界面据此丢弃排队里的过期结果。"""
        return self._load_epoch

    def _stamp(self, path: str) -> tuple[int, int, float] | None:
        """这一份的"资源版本"：mtime 到秒 + 大小 + 这次备课的 `created`。

        笔记只在这一摊的内存里（`Session.note_for`）：课件没动、但重新备过课，
        `created` 会刷新，这里就认成变了，必须重新挂载。
        """
        try:
            stat = Path(path).stat()
        except OSError:
            return None
        note = self._note_for(path)
        version = float(note.created) if note is not None else 0.0
        return int(stat.st_mtime), int(stat.st_size), version

    def _in_loaded_pool(self, path: str) -> bool:
        """目标是不是当前已挂内容池里的另一份文件。"""
        if self._lesson is None:
            return False
        return any(
            item.get("path") and prep.same_file(str(item["path"]), path)
            for item in self._lesson.sources
        )

    @staticmethod
    def _requested_current_was_skipped(
        target: str, is_folder: bool, lesson: Lesson
    ) -> bool:
        """老师点名的当前文件没当成主讲件：通常是它损坏/加密，被选件逻辑跳过了。

        文件夹模式本来就可能自动选另一份主讲件，不能算失败；只有老师明确打开
        单个文件、回来的主讲件却不是它时，才不能把成功状态记在坏文件名下。
        """
        if is_folder:
            return False
        # 测试桩或旧缓存可能不带 sources：没有证据时按成功处理，不靠空列表猜失败。
        target_in_sources = any(
            item.get("path") and prep.same_file(str(item["path"]), target)
            for item in lesson.sources
        )
        if not target_in_sources:
            return False
        main_path = next(
            (
                str(item.get("path") or "")
                for item in lesson.sources
                if item.get("role") == "main" and item.get("path")
            ),
            "",
        )
        return not main_path or not prep.same_file(main_path, target)

    def _take_conversation(self) -> list[dict[str, str]]:
        """换课件时只带走聊天记录，不带走旧课件的检索结果。

        旧问答对象一扔，老师刚才说的话不能跟着没；但旧对象的 lesson 不能
        一起搬过去，否则新课件还没读好时会拿上一份回答。只复制最近几轮；
        取走后清空 `_carried_history`，当前问答对象自己的历史不动——若它在
        换挂途中被卸下，迟到的旧结果会按对象身份去重补回，不会重复插两遍。
        """
        orchestrator = self._orchestrator
        if orchestrator is None:
            history = list(self._carried_history)
        else:
            history = list(orchestrator.history)
        self._carried_history = []
        return history[-HISTORY_TURNS * 2 :]

    def reuses(self, path: str) -> bool:
        """这一份是不是**已经挂在手里**，或者**正在读**。

        老师先拖进来、再用 PowerPoint 打开同一份，是两个入口指向同一件事：
        装载只该有一次。正在读同一份就复用那趟；已经读好且文件没变就直接认。
        """
        if self._loading:
            return path == self._load_target and not self._reload
        if path != self._loaded or self._loaded_stamp is None:
            return False
        stamp = self._stamp(path)
        return stamp is None or stamp == self._loaded_stamp

    def attach_lesson_file(self, path: str | None) -> None:
        """老师放映的课件换了，就在后台把那页的文字读进来（不卡界面）。

        只认一个键：`_stamp`（文件 mtime/大小 + 这轮笔记的 created）。
        同路径、同版本就什么都不做；版本变了才重读，且旧问答保留到新对象建好。
        """
        if not path:
            return
        self._load_target = path
        stamp = self._stamp(path)
        same = path == self._loaded
        changed = same and stamp is not None and stamp != self._loaded_stamp
        failed = self._failed
        if failed is not None and failed[0] == path and failed[1] == stamp:
            permanent, failed_at = failed[2], failed[3]
            if permanent or time.monotonic() - failed_at < FAILED_RETRY_S:
                # 上次就是它读不上、文件也没变：再读一遍只会再弹一次同样的错。
                # 仍要报一次「没读上」：界面那头已 begin_loading，等这个事件收口
                log(f"这份读不上，不再重试 {Path(path).name}")
                self.emit({"type": "lesson", "ok": False, "path": path, "epoch": self._load_epoch})
                return
            log(f"上次是临时读不成，过了 {FAILED_RETRY_S:.0f} 秒，再试一次 {Path(path).name}")
        if self._loading:
            if changed:
                self._reload = True
            return
        if same and not changed and self._orchestrator is not None and self._lesson is not None:
            self.emit({
                "type": "lesson", "ok": True, "path": path,
                "version": self._loaded_stamp, "lesson": self._lesson,
                "epoch": self._load_epoch,
            })
            return
        self._loading = True
        same_pool = self._in_loaded_pool(path)
        if not same and not same_pool:
            # 换的是另一份池外文件：旧课件先撤，避免拿上一份回答；
            # 聊天记录单独留下，新课件读好后再接回去（遗留 17）。
            self._carried_history = self._take_conversation()
            self._lesson = None
            self._orchestrator = None
        elif same:
            # 同路径重读：旧问答先留着，新的建好再换
            self._reload = True
        threading.Thread(
            target=self._load_lesson_loop, args=(self._load_epoch,),
            name="pet-lesson", daemon=True,
        ).start()

    def attach_lesson_folder(self, folder: str | None) -> None:
        """没有课本的课：把这一整个文件夹当资料挂上（问哪段按问题捞）。"""
        if not folder:
            return
        self.attach_lesson_file(folder)

    def invalidate_loaded(self) -> None:
        """让下一次挂载把同一份当成改过：只清版本键，现有问答留到新对象建好。"""
        self._loaded_stamp = None

    def detach_lesson(self) -> None:
        """桌上空了（清单删光 / 课件关了）：立刻停止用旧文件答问题。

        判据只看「这摊还剩什么」，不看老师做了哪个动作（D32/D35）；
        正在解析的那份读完后也不会再挂上。加载状态一并收掉：
        卸掉之后还停在 loading，提问门就永远挡着（B13）。
        """
        self._load_epoch += 1
        self._loading = False
        self._load_target = None
        self._lesson = None
        self._note = None
        self._loaded = None
        self._loaded_stamp = None
        self._reload = False
        self._failed = None     # 桌上清空了：下次再把那份拖进来，给它一次机会
        # 换回通用模式。清成 None 会让"按住说话"永远只回"还在准备，稍等"：
        # 一堂课中间关掉 PPT，老师就再也问不了话，只能重启。
        # 资料撤了不等于刚才聊的话也该忘：只带走聊天，不带旧材料。
        self._carried_history = self._take_conversation()
        self._orchestrator = self._build_orchestrator(_general_lesson(), None)

    @property
    def preparing(self) -> bool:
        """备课那一轮还在跑：这时候别再插一轮，读完接着排（D1）。"""
        return self._preparing

    def prepare(self, path: str, files: list[str] | None = None,
                *, no_deck: bool = False) -> None:
        """课前备课：把这一课整份文件夹读进来，写一份笔记。不卡界面。

        `files` 是老师拖进备课框的那几份：给了就只读它们，不去扫隔壁的课件。
        `no_deck` 表示这一课明确不要课本：即使清单里还有够格的文件也不自动挑。
        """
        if self._preparing:
            self.emit({"type": "notice", "message": "正在备课，等它读完"})
            return
        self._preparing = True
        self._prep_cancel = threading.Event()
        threading.Thread(
            target=self._prepare_loop,
            args=(path, files, self._prep_cancel, no_deck),
            name="pet-prep",
            daemon=True,
        ).start()

    def cancel_prepare(self) -> None:
        """老师在框里点了取消：让后台那一轮自己停下，不写半成品。"""
        if self._prep_cancel is not None:
            self._prep_cancel.set()

    def _prepare_loop(
        self, path: str, files: list[str] | None = None,
        cancel: threading.Event | None = None, no_deck: bool = False,
    ) -> None:
        stop = cancel.is_set if cancel is not None else None
        # 每章一句话的钩子只在备课期给：mock 的假服务商不参与（它的回答是假的，
        # 写进地图会骗老师）；问答层那次 funnel.build 从来不传，地图靠缓存。
        summarize = None if self.settings.mock else self._summarize_chapters
        try:
            note = prep.prepare(path, progress=self._prep_progress, files=files,
                                cancelled=stop, settings=self.settings,
                                no_deck=no_deck, summarize=summarize)
        except prep.PrepCancelled:
            self._preparing = False
            self._prep_cancel = None
            self.emit({"type": "prep", "ok": False, "cancelled": True,
                       "message": "备课已取消，清单还在，动了清单就重新读"})
            return
        except prep.PrepError as exc:
            self._preparing = False
            self._prep_cancel = None
            log(f"备课失败 {exc}")
            self.emit({"type": "prep", "ok": False, "message": f"备课失败：{exc}"})
            return
        except Exception as exc:
            self._preparing = False
            self._prep_cancel = None
            log(f"备课失败 {type(exc).__name__}: {exc}")
            self.emit({"type": "prep", "ok": False, "message": "备课失败，看日志"})
            return
        finally:
            self._preparing = False
            self._prep_cancel = None

        # 结果只报一次：备课框开着就写在框里，框关了才落到桌宠的卡片上。
        # `note` 是这份笔记本身：读文件这层不存它，交给 `Session` 记账（谁要问都问它）。
        # `note.headline()` 不传 real_pages：笔记自己记着这份有没有真页码
        # （`PrepNote.real_pages`），备课框这条消息不会再说成「N 页」（审核 P2-1）。
        self.emit({"type": "prep", "ok": True, "message": note.headline(),
                   "main": note.main_file, "folder": note.folder, "note": note})
        # 提醒单独说：卡片一次只显示一条，混在一起会被截断，
        # 而“哪几页答不上”才是老师此刻真正要知道的。
        # prepared 后还会挂载同一个 lesson，同一句扫描版提醒别再弹第二遍。
        self._suppress_ready_warnings = set(note.warnings)
        for item in note.warnings[:2]:
            self.emit({"type": "notice", "message": item})
        # 只报“主讲件是谁”；挂不挂由桌宠按“有没有人在放映”决定：
        # 没人在放就立刻挂上，有人正放另一份就只装资料、不抢主件。
        self.emit({"type": "prepared", "main": note.main_file, "folder": note.folder})

    def _prep_progress(self, done: int, total: int) -> None:
        self.emit({"type": "prep_progress", "done": done, "total": total})

    def _load_lesson_loop(self, epoch: int | None = None) -> None:
        """把"当前想看的那份"读进来；读的期间又换了，就接着读新的那份。

        以前换课件的请求在加载期间会被直接 return 掉，老师从一份 PPT 切到另一份时，
        数字人嘴上还在讲上一份——课堂上看不出错，但问什么都答偏。
        `epoch` 是开这条线程时的挂载代次：中途 detach 过就作废，不能再往旧状态上写。
        """
        def obsolete() -> bool:
            return epoch is not None and epoch != self._load_epoch

        # 事件里带开线程时捕获的代次，不读 self._load_epoch：否则检查完到 emit 之间
        # 恰好 detach 时，迟到结果会披着新代次绕过界面过滤。
        emit_epoch = self._load_epoch if epoch is None else epoch
        try:
            while True:
                if obsolete():
                    return
                target = self._load_target
                if not target:
                    return
                reload = self._reload
                self._reload = False
                same = target == self._loaded
                if same and not reload and self._orchestrator is not None and self._lesson is not None:
                    return
                same_pool = self._in_loaded_pool(target)
                is_folder = Path(target).is_dir()
                # 备过课的课件：按它那一整个文件夹读，同一文件夹里的备案、教材才会
                # 跟着进来（P0 的分档就作用在这里）。没备过课就只读正在放的这一份，
                # 免得老师桌面上随手一个文件夹里的别的东西被当成本课资料。
                note = self._note_for(target)
                # 页笔记按备课时那份主讲件的页号挂：换一份来挂，页号对不上，不跟过来。
                # 整摊资料照用——它们不挑主讲件是谁。
                notes = note if (
                    note is None or not note.main_file
                    or prep.same_file(note.main_file, target)
                ) else None
                folder = Path(note.folder) if note is not None else None
                if folder is None and is_folder:
                    folder = Path(target)
                if folder is not None and not folder.is_dir():
                    folder = None

                def notice(message: str) -> None:
                    self.emit({"type": "notice", "message": message})

                # 备过课的按备课时老师拖的那几份读：两次漏斗输入必须严格一致，
                # 否则"笔记 = AI 实际拿到的"是假象（问答会把没拖的同夹资料也算上）。
                chosen = None
                if note is not None and folder is not None:
                    picked = [
                        str(Path(item.get("path") or folder / str(item.get("name") or "")))
                        for item in note.sources
                        if item.get("name")
                    ]
                    chosen = picked or None
                # 没备过课（或这份不在任何笔记里）：也别只读当前这一份——
                # 桌上的资料全部带上，再补上当前正开/正放的那份（B7）。
                if note is None and not is_folder:
                    desk = [str(raw) for raw in (self._materials() or ()) if raw]
                    if desk:
                        folder = Path(target).parent
                        chosen = list(desk)
                        chosen.sort(key=lambda raw: (not prep.same_file(raw, target), raw))
                # 当前这份本身必须进上下文（即便它不在笔记来源/桌上清单里）
                if (
                    chosen is not None and not is_folder
                    and not any(prep.same_file(item, target) for item in chosen)
                ):
                    chosen.insert(0, target)
                # 没有课本的课：明确不许自动挑一份，否则删掉的课文会自己长回来。
                # 只在"读整个文件夹"时管这条——老师真在放映一份课件，页码就得跟它走。
                allow_main = not (
                    is_folder and note is not None and not note.main_file
                )

                try:
                    try:
                        # settings 必须递进去：看图开关、各模型位都在这份设置里，
                        # 不传就落回出厂默认（没 Key、不开图），等于白设。
                        lesson = (
                            load_lesson(
                                folder, main_file=None if is_folder else target,
                                on_status=notice, settings=self.settings,
                                files=chosen, allow_main=allow_main,
                            )
                            if folder is not None
                            else load_lesson(
                                Path(target), on_status=notice, settings=self.settings,
                            )
                        )
                    except Exception:
                        if folder is None or is_folder:
                            raise
                        # 文件夹里有什么读不动，退回只读这一份，课先上起来
                        log(f"按文件夹读失败，退回单文件 {Path(target).name}")
                        lesson = load_lesson(
                            Path(target), on_status=notice, settings=self.settings,
                        )
                except LessonError as exc:
                    if obsolete():
                        return
                    if self._load_target != target:
                        # 读的过程中老师已经切到别的文件：这份失败与当前课无关，
                        # 不许清掉最新目标、退回通用问答或弹“当前课件失败”。
                        log(f"旧目标解析失败，已跳过 {Path(target).name}: {exc}")
                        continue
                    # 读不进来就认了：留着 _load_target 会无限重试同一个坏文件
                    self._load_target = None
                    # 解析层明说「读不了」（老格式 .ppt、损坏、加密）是事实：记死，
                    # 同一份不再重读（审查问题 6）。
                    self._failed = (target, self._stamp(target), True, time.monotonic())
                    if not same and not same_pool:
                        self._lesson = None
                        self._note = None
                        self._loaded = None
                        self._loaded_stamp = None
                        # 换文件失败：退回通用问答，按麦不能永远停在“还在准备”。
                        # 旧问答已被撤掉时，聊天记录在 _carried_history 里；
                        # 同文件重读失败时旧对象还在，先把它的对话交接出来。
                        if self._orchestrator is not None:
                            self._carried_history = self._take_conversation()
                        self._orchestrator = self._build_orchestrator(_general_lesson(), None)
                    log(f"课件解析失败 {Path(target).name}: {exc}")
                    self.emit({"type": "lesson", "ok": False, "path": target, "epoch": emit_epoch})
                    self.emit({"type": "notice", "message": str(exc)})
                    return
                except Exception as exc:
                    if obsolete():
                        return
                    if self._load_target != target:
                        log(f"旧目标读取异常，已跳过 {Path(target).name}: {type(exc).__name__}")
                        continue
                    self._load_target = None
                    # 其它异常多半是临时的（文件被占用、U 盘抖一下、网络盘超时）：
                    # 记一笔但不当事实，过 `FAILED_RETRY_S` 再给一次机会
                    # （2026-12-21 审核 P2-3）。否则老师只能重开程序才能再试。
                    self._failed = (target, self._stamp(target), False, time.monotonic())
                    if not same and not same_pool:
                        self._lesson = None
                        self._note = None
                        self._loaded = None
                        self._loaded_stamp = None
                        if self._orchestrator is not None:
                            self._carried_history = self._take_conversation()
                        self._orchestrator = self._build_orchestrator(_general_lesson(), None)
                    log(f"课件解析失败 {Path(target).name}: {type(exc).__name__}: {exc}")
                    self.emit({"type": "lesson", "ok": False, "path": target, "epoch": emit_epoch})
                    self.emit({"type": "notice", "message": "课件没读进来，换一份试试"})
                    return
                if obsolete():
                    return
                if self._load_target != target:
                    continue          # 读的这段时间里又换了课件，这份丢掉
                loaded_stamp = self._stamp(target)
                if obsolete():
                    return
                if self._load_target != target:
                    continue
                bad_current = self._requested_current_was_skipped(
                    target, is_folder, lesson
                )
                answer_notes = None if bad_current else notes
                # 先把对话交接出来，等新对象建好、二次确认代次没变后再一次写回；
                # 否则 detach 恰好发生在建对象期间时，旧课件会被写回手里（复审 P1 补口）。
                if self._orchestrator is not None:
                    carried = self._take_conversation()
                else:
                    carried = list(self._carried_history)
                    self._carried_history = []
                orchestrator = self._build_orchestrator(
                    lesson, answer_notes, history=carried
                )
                if obsolete() or self._load_target != target:
                    if carried:
                        # 期间 detach 可能已把同一段对话搬进新对象，这里按对象身份去重补回，
                        # 避免同路径重读时把最近几轮重复插一遍（复审第三轮）。
                        restore = carried[-HISTORY_TURNS * 2 :]
                        if self._orchestrator is not None:
                            history = self._orchestrator.history
                            known = {id(item) for item in history}
                            history[:0] = [item for item in restore if id(item) not in known]
                        else:
                            known = {id(item) for item in self._carried_history}
                            extra = [item for item in restore if id(item) not in known]
                            self._carried_history = extra + self._carried_history
                    if obsolete():
                        return
                    continue
                self._lesson = lesson
                self._orchestrator = orchestrator
                if bad_current:
                    # 坏的是老师刚切到的当前件：状态必须按失败报，不能让另一份好资料
                    # 顶替它的“已备好”版本号。lesson/orchestrator 仍保留同池资料供提问。
                    self._failed = (target, loaded_stamp, True, time.monotonic())
                    self._loaded = None
                    self._loaded_stamp = None
                    self._note = None
                    self._load_target = None
                    self.emit({
                        "type": "lesson", "ok": False, "path": target,
                        "epoch": emit_epoch,
                    })
                    name = Path(target).stem
                    message = next(
                        (item for item in lesson.warnings if name and name in item),
                        f"《{name}》打不开，可能加密或损坏",
                    )
                    self.emit({"type": "notice", "message": message})
                    self._prepare_vectors(self._orchestrator)
                    return

                self._failed = None
                self._loaded = target
                self._loaded_stamp = loaded_stamp
                self._note = note
                self.emit({
                    "type": "lesson", "ok": True, "path": target,
                    "version": self._loaded_stamp, "lesson": lesson,
                    "epoch": emit_epoch,
                })
                # 课件读完就能问：坐标在后台算、算完自己装上去，不再挡在就绪前面（复查 P1-1）
                self._prepare_vectors(self._orchestrator)
                self._warm_llm()
                log(f"课件就位 {lesson.page_count} 页 {lesson.title}"
                    f" 笔记={'有' if note else '无'}"
                    f" 来源={len(lesson.sources)}")
                # 一句交代：用了什么当课件、从资料里捞了多少。老师不用开面板也知道。
                self.emit({
                    "type": "notice",
                    "message": _ready_message(notes, lesson, self._orchestrator, pool=note),
                    "seconds": READY_NOTICE_S, "limit": READY_NOTICE_LIMIT,
                })
                # 挂了课件就顺带说一声哪几页读不出来；备课完成时已说过的不重复。
                suppressed = self._suppress_ready_warnings
                self._suppress_ready_warnings = set()
                for item in lesson.warnings[:2]:
                    if item not in suppressed:
                        self.emit({"type": "notice", "message": item})
                if self._reload:
                    continue          # 读的这段时间里又来了 force / 文件又变了
                return
        finally:
            if epoch is None or epoch == self._load_epoch:
                self._loading = False
                # 收尾的瞬间又来了新请求：它看到 _loading 还在就提前返回了，这里补一次
                if self._load_target and self._load_target != self._loaded:
                    self.attach_lesson_file(self._load_target)
            # 否则这轮已被 detach 作废：别动新那轮的 loading 状态

    def refresh_prompt(self) -> None:
        """备课补好的章地图已经进了漏斗缓存：让当轮提示词立刻用上它（D2）。

        pptx/pdf 会因笔记更新而重挂，新 Orchestrator 建的时候自己就带上了地图；
        docx/md/html 只在池里换指针、不重挂，只剩这条重拼能救当轮提示词。
        """
        orch = self._orchestrator
        if orch is None or self._loop is None:
            return
        self._loop.call_soon_threadsafe(orch.refresh_materials)

    def _build_orchestrator(
        self, lesson: Lesson, note: prep.PrepNote | None,
        *, history: list[dict[str, str]] | None = None,
    ) -> Orchestrator:
        """把这一课的材料交给问答：整份课件、全部资料、当前页笔记。

        资料从哪来只有一条路——老师拖进来。捞好的段落按文件指纹记在进程内存里
        （`funnel._PEELS`），这一摊里第二次备课不重捞；课件原文那份缓存才落盘
        （`lesson.py`），重开同一份不必再拆一遍 zip。
        """
        if history is None:
            history = self._carried_history
            self._carried_history = []
        orch = Orchestrator(
            lesson,
            self.settings,
            self._asr,
            self._llm,
            self._tts,
            self._on_turn_event,
            page_notes=note.pages if note else None,
            embedder=self._embed.embedder,
        )
        orch.set_focus(self._current())
        if history:
            # 只带一次：第一次建问答对象时接上，之后换课件重挂不该再复制一遍
            orch.history[:0] = history[-HISTORY_TURNS * 2 :]
        return orch

    def history(self) -> list[dict[str, str]]:
        """现在这份问答对象手里的对话记录（给重建语音时带走）。"""
        orch = self._orchestrator
        return list(orch.history) if orch is not None else list(self._carried_history)

    def _prepare_vectors(self, orch: Orchestrator | None = None) -> None:
        """课件读完就放行，坐标在后台算好再装上去（D24/D29，复查 P1-1）。

        以前这里阻塞在加载线程里（最多 60 秒），老师按麦只能听到「这份还在读」。
        现在：词面索引在一条后台线程建好（第一次提问不用现分词），坐标在另一条
        后台线程里算，算完热装到问答对象的检索器上；算不成退回按字找、说一句。
        挂着的那份已经换走时不再往界面说旧课的通知。
        """
        previous, self._vector_future = self._vector_future, None
        if previous is not None and not previous.done():
            previous.cancel()
        orch = orch or self._orchestrator
        if orch is None:
            return
        # 词面索引顺手在后台建好：第一次提问不用现分词（审查问题 16）。
        # 和坐标算不算得成无关——没配坐标服务时更要靠它。
        threading.Thread(
            target=orch.retriever.warm, name="pet-warm-index", daemon=True
        ).start()
        if self._embed.embedder is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(orch.retriever.prepare(), VECTOR_TIMEOUT_S), self._loop
        )
        self._vector_future = future
        threading.Thread(
            target=self._await_vectors, args=(orch, future),
            name="pet-vectors", daemon=True,
        ).start()

    def _await_vectors(self, orch: Orchestrator, future: Any) -> None:
        """等后台坐标算完：只写日志，失败时说一句（在当前还是这份时才说）。"""
        try:
            # 外层比内层多等几秒：让 wait_for 先自己超时收场，这里只兜"循环卡住"
            future.result(VECTOR_TIMEOUT_S + 5.0)
        except CancelledError:
            # 主动掐停的旧任务不是故障：不记错、不往界面发"按意思找没做成"
            log("旧坐标任务已取消")
            return
        except Exception as exc:
            log(f"坐标没算成 {type(exc).__name__}: {exc}")
            if orch is self._orchestrator:
                self.emit({"type": "notice", "message": "按意思找没做成，这一课先按字找"})
            return
        notice = orch.retriever.take_notice()
        if notice and orch is self._orchestrator:
            self.emit({"type": "notice", "message": notice})

    def _summarize_chapters(
        self, name: str, chapters: list[tuple[str, str]]
    ) -> list[str | None] | None:
        """备课线程里给大文件摘「每章一句话」（D23/D24）。

        按批送模型（每批最多 SUMMARY_BATCH 章）：几百章一次塞进去会被截断、
        行数对不上整份退回，白等还烧钱；分批以后一批失败只缺那几章（位置留
        None），不连累整本（审查问题 7）。总耗时仍封顶 SUMMARY_TIMEOUT_S，
        备课线程轮询取消记号，点了取消立刻掐掉（D18）。

        全部没做成返回 None——地图退回目录＋开头（D24：绝不卡住整批）。
        """
        if not chapters:
            return None

        async def ask(batch: list[tuple[str, str]], offset: int) -> list[str | None]:
            asked = "\n".join(
                f"{index}. {heading}：{head}"
                for index, (heading, head) in enumerate(batch, start=offset + 1)
            )
            prompt = (
                f"下面是《{name}》的章节清单，每章附了开头几句。"
                "请给每一章写一句话概括，要能让人看出这一章讲什么。"
                f"一共 {len(batch)} 行，每行就那一句话，不要编号、不要多余的话。\n\n{asked}"
            )
            answer: list[str] = []
            async for delta in self._llm.stream(
                [{"role": "user", "content": prompt}], max_tokens=2000
            ):
                answer.append(delta)
            lines = [line.strip() for line in "".join(answer).splitlines() if line.strip()]
            if len(lines) != len(batch):
                # 对不上数只丢这一批：错位挂到别的章名下比缺几句更糟
                log(f"《{name}》章句子这一批 {len(lines)} 行对不上 {len(batch)} 章，这一批跳过")
                return [None] * len(batch)
            return list(lines)

        deadline = time.monotonic() + SUMMARY_TIMEOUT_S

        async def job() -> list[str | None] | None:
            out: list[str | None] = []
            any_ok = False
            for offset in range(0, len(chapters), SUMMARY_BATCH):
                batch = chapters[offset : offset + SUMMARY_BATCH]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    got: list[str | None] = [None] * len(batch)
                else:
                    try:
                        got = await asyncio.wait_for(ask(batch, offset), remaining)
                    except Exception as exc:
                        log(f"每章一句话这一批没做成《{name}》 {type(exc).__name__}: {exc}")
                        got = [None] * len(batch)
                if any(item for item in got):
                    any_ok = True
                out.extend(got)
            return out if any_ok else None

        future = asyncio.run_coroutine_threadsafe(job(), self._loop)
        # 取消按钮不能等、90 秒才生效：轮流看一眼取消记号，点了就掐掉（D18）
        cancel = getattr(self, "_prep_cancel", None)
        hard_deadline = time.monotonic() + SUMMARY_TIMEOUT_S + 5.0
        while not future.done():
            if cancel is not None and cancel.is_set():
                future.cancel()
                return None
            remaining = hard_deadline - time.monotonic()
            if remaining <= 0:
                future.cancel()
                log(f"每章一句话没做成《{name}》 TimeoutError: 等待超时")
                return None
            wait([future], timeout=min(0.2, remaining))
        try:
            return future.result()
        except Exception as exc:
            log(f"每章一句话没做成《{name}》 {type(exc).__name__}: {exc}")
            return None

    def warm(self) -> None:
        """先把识别、合成、模型各热一次：冷启动那一两秒不该让老师在第一句话上等。

        模型这一路以前漏了：识别和合成都连好了，可第一句还得等它把整份课件
        读进去（一万多字），那才是最明显的那一段。
        """
        # 坐标服务这一位只在"借了别家 Key"或"这家没有这服务"时才说一句（D31），
        # 正常配好时不啰嗦。开机说一次就够，别每轮提醒。
        if self._embed.notice:
            self.emit({"type": "notice", "message": self._embed.notice})
        self._warm_llm()

        async def job() -> None:
            try:
                session = await self._asr.open(self.settings.input_sample_rate)
                try:
                    await session.push(bytes(3200))
                    await session.finish()
                finally:
                    await session.close()
            except Exception as exc:
                log(f"预热识别失败 {type(exc).__name__}: {exc}")
            prewarm = getattr(self._tts, "prewarm", None)
            if prewarm is not None:
                await prewarm()

        asyncio.run_coroutine_threadsafe(job(), self._loop)

    def _warm_llm(self) -> None:
        """把这一课的提示词先送进去一遍，让模型那头读完、缓存建好。

        老师按下麦克风的那一刻，不该还在等"读完一万多字"。预热只出一个 token，
        回答直接丢掉，不进历史、不朗读、不花钱（一次不到一分钱）。
        哪一份问答热过了要记住：换课件、加删资料都会重建问答，那时才需要再热。
        """
        orchestrator = self._orchestrator
        if orchestrator is None or not self.settings.api_key:
            return
        if self._warmed == id(orchestrator):
            return
        self._warmed = id(orchestrator)

        async def job() -> None:
            started = time.monotonic()
            try:
                async for _ in self._llm.stream(orchestrator.warmup_messages(), max_tokens=1):
                    pass
            except Exception as exc:
                # 预热失败不影响正事：老师真问的时候会走同一条路，该报错那时再报
                log(f"预热模型失败 {type(exc).__name__}: {exc}")
                return
            cost = time.monotonic() - started
            log(f"模型预热完成 {cost:.1f} 秒 课件={orchestrator.lesson.lesson_id}")
            if self._asked:
                return          # 已经在问了，就别在中间插一句"准备好了"
            self.emit({"type": "notice", "message": "准备好了，按住说话就能问"})

        asyncio.run_coroutine_threadsafe(job(), self._loop)

    def _ask_gate(self) -> str | None:
        """提问前的唯一门：None＝可以问；否则就是给老师的那句提示。"""
        if self._gate is not None:
            blocked = self._gate()
            if blocked is None:
                notice = self._failed_notice()
                if notice:
                    self.emit({"type": "notice", "message": notice, "seconds": 6.0, "limit": 60})
            return blocked
        if self._orchestrator is not None:
            return None
        return "课件还在读，等一下再问" if self._loading else "还在准备，稍等"

    def press(self) -> None:
        if self._recording:
            # 上一段还没松手（菜单抢键、热键丢了松手信号）：重按不能把那段录音直接扔掉
            log("已在录音，忽略重复按键")
            return
        blocked = self._ask_gate()
        if blocked is not None:
            log(f"按住说话但问答未就绪 loading={self._loading}")
            self.emit({"type": "notice", "message": blocked})
            return
        self._asked = True
        self._ask_serial += 1
        self._turn_id = -1          # 新一轮还没开始，旧一轮的声音先别接
        if self._future is not None and not self._future.done():
            # 老师重新按住话筒＝把上一轮打断：这一轮已经说出口的话要进对话记录，
            # 下一句“接着讲”才接得上（其余出口一律不写，见 `_run_command`）。
            self._cancel_reason = (self._ask_serial - 1, "interrupt")
            self._future.cancel()
        self._stop_say()
        self.player.stop()

        # 按住说的这几秒里把合成连接热好，松手时少等一次建连。
        prewarm = getattr(self._tts, "prewarm", None)
        if prewarm is not None:
            asyncio.run_coroutine_threadsafe(prewarm(), self._loop)

        # 先把这一轮的会话备好再开麦：开麦那一瞬间录音回调就开始跑了，
        # 那时 _live 必须已经存在，否则开口的几十毫秒会掉进空档。
        # 只是建对象、不连网——真正建连在 start() 之后，免得麦打不开还白连一次。
        live = LiveAsr(self._asr, self.settings.input_sample_rate, self._loop)
        self._live = live
        ok, message = self.recorder.start()
        if not ok:
            self._live = None
            log(f"麦克风打不开：{message}")
            self.emit({"type": "notice", "message": message})
            return
        live.start()
        self._recording = True
        log("开始录音")
        self.emit({"type": "state", "state": "listening"})

    def release(self, page: int | None) -> None:
        if not self._recording:
            return
        self._recording = False
        pcm = self.recorder.stop()
        live, self._live = self._live, None
        log(f"松开录音 {len(pcm)} 字节")
        if live is None or len(pcm) < MIN_BYTES:
            if live is not None:
                live.cancel()
            self.emit({"type": "state", "state": "idle"})
            self.emit({"type": "notice", "message": "按住再说一次"})
            return
        self.emit({"type": "state", "state": "thinking"})
        self._audio_seen = False
        self._turn_done = False
        # 音频早就推进去了，这里交给事件循环只是等最后几百毫秒的结果。
        # 页码没读到就原样传 None：假装在第 1 页，答的就和屏幕对不上了。
        self._future = asyncio.run_coroutine_threadsafe(
            self._answer(live, page, self._ask_serial), self._loop
        )

    def cancel(self) -> None:
        """不算一次提问地收麦：弹菜单、开设置窗、鼠标被别的窗口抢走时用。

        和 `release` 只差在结果：松手是要发问，这里是把这半句直接扔掉，
        不提交、不出声，麦克风马上放开。
        """
        if not self._recording:
            return
        self._recording = False
        self.recorder.stop()
        live, self._live = self._live, None
        if live is not None:
            live.cancel()
        log("录音中途收掉（不提交）")
        self.emit({"type": "state", "state": "idle"})

    def close(self) -> None:
        self._recording = False
        self._stop_say()
        # 正在飞的那一轮也要收掉：不取消的话它的声音/状态还会往已死的界面上发，
        # 而且没有任何归位事件，小人会一直停在「我想想」（审查问题 25）
        future = self._future
        if future is not None and not future.done():
            future.cancel()
        vector_future = self._vector_future
        if vector_future is not None and not vector_future.done():
            vector_future.cancel()
        self.recorder.close()
        self.player.close()
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except RuntimeError:
            pass

    def _stop_say(self) -> None:
        """停掉命令回执：按麦、新提问、新命令来了，半截回执不许再往播放器塞（D14）。"""
        self._say_serial += 1
        future, self._say_future = self._say_future, None
        if future is not None and not future.done():
            future.cancel()

    def speak(self, text: str) -> None:
        """把一句现成话直接念出来（命令的回执）：不过模型、不进对话记录。

        语气沿用回答那套里的 [提醒] 档——慢一点、沉一点，像在叫人，不像念通知。
        正在答题或按着麦时不出声：两条声音挤进同一个播放器会叠成杂音。
        """
        if self._recording or not self.player.is_idle():
            return
        rate, pitch = TONES["提醒"]
        self._say_serial += 1
        serial = self._say_serial

        async def job() -> None:
            task = None
            try:
                task = self._tts.open(
                    rate=round(rate * self.settings.speech_rate, 2), pitch=pitch
                )
                await task.push(text)
                await task.finish()
                async for chunk in task.audio():
                    if serial != self._say_serial:
                        break
                    if chunk.pcm:
                        self.player.enqueue(chunk.pcm)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log(f"这句话没念出来 {type(exc).__name__}: {exc}")
            finally:
                if task is not None:
                    with contextlib.suppress(Exception):
                        await task.close()

        self._say_future = asyncio.run_coroutine_threadsafe(job(), self._loop)

    def ask_text(self, text: str, page: int | None) -> bool:
        """打字提问：和按住说话走同一条问答管线，只是跳过录音和识别。

        识别没听清、麦克风坏了、教室太吵都可以改打字。正在放的上一轮先停掉，
        按着麦还没来得及松手的话，也先把这一轮录音收掉，别让麦克风继续喂给
        一个没人听的会话。

        返回 True＝这一句已受理（命令也算）；False＝被门挡回去了，调用方别把
        老师打的字清掉——白打一遍比留着更烦（审查问题 30）。
        """
        question = text.strip()
        if not question:
            return True
        command = commands.parse(question, typed=True)
        if command:
            self._run_command(command)
            return True
        orchestrator = self._orchestrator
        blocked = self._ask_gate()
        if blocked is not None:
            log(f"打字提问但问答未就绪 loading={self._loading}")
            self.emit({"type": "notice", "message": blocked})
            return False

        if self._recording:
            self._recording = False
            self.recorder.stop()
            live, self._live = self._live, None
            if live is not None:
                live.cancel()
        self._asked = True
        self._ask_serial += 1
        self._turn_id = -1          # 旧一轮的声音先别接
        if self._future is not None and not self._future.done():
            # 新问题顶掉旧轮：半截答案没有意义，不写历史（与打断区分开）。
            self._cancel_reason = (self._ask_serial - 1, "supersede")
            self._future.cancel()
        self._stop_say()
        self.player.stop()

        prewarm = getattr(self._tts, "prewarm", None)
        if prewarm is not None:
            asyncio.run_coroutine_threadsafe(prewarm(), self._loop)

        self.emit({"type": "state", "state": "thinking"})
        self._audio_seen = False
        self._turn_done = False
        self.emit({"type": "question", "text": question})
        log(
            f"打字提问：{question}（第 {page} 页）"
            if page
            else f"打字提问：{question}（页码没读到）"
        )
        self._future = asyncio.run_coroutine_threadsafe(
            self._ask(orchestrator, question, page, self._ask_serial), self._loop
        )
        return True

    def _run_command(self, name: str) -> None:
        """本地命令：不录音、不问模型，判定完就交给桌宠去执行。

        先把正在跑的那一轮收掉——"重来/退出"是一个新动作，不是接着上一句说。
        语音这条路进来时界面已经显示"正在想…"（`release` 里就发了），这里必须
        收回成 idle，否则桌宠会一直挂着"正在想"；打字那条本来就还没进 thinking，
        多发一次 idle 也无害，所以两边共用这一个收尾。

        `_ask_serial` 加一是关键：在飞的那一轮作废之后，`orchestrator.ask` 会走
        CancelledError 分支。带上原因：重来／退出一律不留，别把半截写进记录。
        """
        self._ask_serial += 1
        # 命令是新动作：旧回答晚到的声音/收尾事件先作废，不能在停声后又塞回播放器。
        self._turn_id = -1
        # 旧 turn_end 也会被上面的代次挡掉；这里直接把播放收尾标记补上，
        # 否则命令短回执播完后 audio_idle 不知道该收口，小人会空挂在“正在说”。
        self._turn_done = True
        if self._future is not None and not self._future.done():
            self._cancel_reason = (
                self._ask_serial - 1, "quit" if name == "quit" else "forget"
            )
            self._future.cancel()
        self._stop_say()            # 上一条命令回执别接着念（D14）
        self.player.stop()          # 正在念的那句停掉：命令的回应不该跟它叠在一起
        self.emit({"type": "state", "state": "idle"})
        self.emit({"type": "command", "name": name})

    # ---------- 内部 ----------

    def _stale(self, serial: int | None) -> bool:
        """这一轮是不是已经被新问题顶掉了。"""
        return serial is not None and serial != self._ask_serial

    def _reason_for(self, serial: int | None) -> str | None:
        """这一轮被取消的原因；序号对不上就当没有（旧原因不许漏到新轮）。"""
        if self._cancel_reason is None:
            return None
        stamped, reason = self._cancel_reason
        return reason if serial is None or stamped == serial else None

    async def _answer(self, live: LiveAsr, page: int | None,
                      serial: int | None = None) -> None:
        if self._stale(serial):
            live.cancel()
            return
        if self._orchestrator is None:
            live.cancel()
            self.emit({"type": "state", "state": "idle"})
            self.emit({"type": "notice", "message": "课件还没读好"})
            return
        try:
            question = (await self._listen(live)).strip()
        except Exception as exc:
            if self._stale(serial):
                return
            log(f"识别失败 {type(exc).__name__}: {exc}")
            self.emit({"type": "state", "state": "idle"})
            # 服务商层给的中文原因（如"还没填 Key：语音先关掉"）要原样说给老师，
            # 不能被统一的"没听清"盖掉（D15）。
            message = (
                str(exc) if isinstance(exc, ProviderError) and str(exc).strip()
                else "没听清，再说一次；想打字就点脚下的横条"
            )
            self.emit({"type": "notice", "message": message})
            # 不自动弹打字框：它会抢走键盘焦点，放映中翻页笔和空格就打进了这个框里
            # （审查问题 19）。老师想打字，点脚下横条拉开输入框就行。
            return

        if self._stale(serial):
            return
        if not question:
            log("识别结果为空")
            self.emit({"type": "state", "state": "idle"})
            self.emit({"type": "notice", "message": "没听清，再说一次；想打字就点脚下的横条"})
            # 不自动弹打字框：抢焦点会吃掉放映中的翻页键（审查问题 19）
            return

        # 命令要在"发给模型"之前拦掉，而且是在识别出人话之后才拦：
        # 说了"重来"却把它当问题发出去，模型会认真解释"重来的意义"。
        command = commands.parse(question, typed=False)
        if command:
            self._run_command(command)
            return

        log(f"识别到：{question}（第 {page} 页）" if page else f"识别到：{question}（页码没读到）")
        self.emit({"type": "question", "text": question})
        orchestrator = self._orchestrator
        if orchestrator is None:
            self.emit({"type": "state", "state": "idle"})
            self.emit({"type": "notice", "message": "课件还在读，等一下再问"})
            return
        await self._ask(orchestrator, question, page, serial)

    async def _read_current_page_image(self, page: int | None, question: str = "") -> None:
        """问到了才读：只补这一轮真正问到的那页，不扫整本、不在翻页时读。"""
        from .orchestrator import _asked_page

        asked = _asked_page(question) if question else None
        page = asked if asked is not None else page
        if page is None or self._lesson is None:
            return
        slide = next((item for item in self._lesson.slides if item.index == page), None)
        if slide is None or slide.image_status not in ("pending", "unavailable"):
            return
        # unavailable 不是永久结论：网络抖一下、导出暂时失败，下一次问到这页
        # 应再试一次。每轮提问只走到这里一次，不会循环烧看图额度（遗留 24）。
        ok = await read_page_image(self._lesson, page, self.settings)
        if not ok:
            self.emit({"type": "notice", "message": "这页图没读出来，先按文字答"})

    async def _ask(self, orchestrator: Orchestrator, question: str, page: int | None,
                   serial: int | None = None) -> None:
        try:
            set_focus = getattr(orchestrator, "set_focus", None)
            if set_focus is not None:
                set_focus(self._current())
            await self._read_current_page_image(page, question)
            await orchestrator.ask(
                question, page, cancel_reason=lambda: self._reason_for(serial)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._stale(serial):
                self.emit({"type": "notice", "message": f"回答失败：{exc}"})
        finally:
            # 有声音就等播放器报“播完”；没声音（或已重新按住说话）才主动归位。
            # 被新问题顶掉的旧一轮不许再发 idle：那会把新一轮的“正在想”擦掉。
            if (not self._stale(serial) and not self._audio_seen
                    and not self._recording):
                self.emit({"type": "state", "state": "idle"})

    async def _listen(self, live: LiveAsr) -> str:
        return await resolve_question(live)

    def _on_mic_frame(self, pcm: bytes) -> None:
        """音频线程回调。只转给当前会话，任何耗时的事都不能在这里做，
        否则录音会断块（声音里能听出咔哒声）。"""
        live = self._live
        if live is not None:
            live.feed(pcm)

    def _on_turn_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "turn_start":
            self._turn_id = event.get("turn_id")
            self.emit({
                "type": "turn_start",
                "turn_id": event.get("turn_id"),
                "page": event.get("page"),
                "asked_page": event.get("asked_page"),
            })
            return
        if kind in ("audio", "tone", "turn_end", "error", "citations"):
            # 上一轮还在路上的声音/句子：新问题已经开始，这些不能再接到这一轮上
            # （参考页也带 turn_id：不查的话，上一轮的页码会串到新一轮尾部）
            turn = event.get("turn_id")
            if turn is not None and self._turn_id is not None and turn != self._turn_id:
                return
        if kind == "citations":
            # 这一轮命中哪几页/哪几份资料：说完后留在条上几秒（只显示，不念）
            items = event.get("items")
            if items:
                self.emit({
                    "type": "citations", "items": list(items),
                    "text": str(event.get("text") or ""),
                })
        elif kind == "audio":
            self._audio_seen = True
            self.player.enqueue(event["pcm"])
        elif kind == "sentence":
            # 一句要念的话（送去合成的时刻，比真正播出早好几句）。
            # 界面上那行字幕靠它排队，什么时候翻页由播放时钟决定，见 bar.py。
            text = str(event.get("text") or "")
            if text:
                self.emit({"type": "sentence", "text": text})
        elif kind == "turn_end":
            # 这一轮的字都变成声音了；播完（或本来没声音）再收口。
            self._turn_done = True
            spoken = str(event.get("spoken") or "")
            answer = str(event.get("answer") or spoken)
            log(f"这一轮说完 {len(spoken)} 字，截断={bool(event.get('truncated'))}")
            self._spoken_chars = len(spoken)
            if answer:
                self.emit({"type": "answer", "text": answer})
            if event.get("truncated"):
                # 答案被长度上限砍断：只进日志老师不知道后半截没了，还以为它就讲到这儿（审查问题 23）
                self.emit({"type": "notice", "message": "回答太长被截断了，让我「接着讲」就能续上",
                           "seconds": 6.0, "limit": 40})
            if self.player.is_idle():
                self.emit({"type": "state", "state": "idle"})
        elif kind == "tone":
            # 语气交给脸：桌宠说完再把鼓励/提醒的表情露出来（说话时保留口型）。
            self.emit({"type": "tone", "tone": str(event.get("tone") or "")})
        elif kind == "notice":
            # 没有轮次归属的普通提示（连接、录音之类），条上一句话就够
            self.emit({"type": "notice", "message": event.get("message", "")})
        elif kind == "error":
            # 轮内失败要原样送到面板留痕（红字 + 落盘），不能降级成条上一条提示
            self.emit({"type": "error", "message": event.get("message", "")})
            # 断网这类中途失败不会再有 turn_end：状态得在这儿自己收口，
            # 否则小人一直停在"正在说"，要等老师下一个动作才复位（D4）。
            # 不跟正常收尾抢：已经排上的声音让它念完，`audio_idle` 到点照样落回待机；
            # 手上没声音就当场落。
            self._turn_done = True
            self._spoken_chars = 0   # 半截话不算语速样本（learn 自己会挡掉 0 字）
            if self.player.is_idle():
                self.emit({"type": "state", "state": "idle"})

    def _on_audio_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "audio_start":
            self.emit({"type": "state", "state": "speaking"})
        elif kind == "audio_level":
            self.emit({"type": "level", "value": event.get("value", 0.0),
                       "rms": event.get("rms", 0.0)})
        elif kind == "audio_idle":
            if self._turn_done:
                seconds = float(event.get("played_s", 0) or 0)
                log(f"这一轮播完 {seconds} 秒声音")
                # 把"这一轮多少字、播了多少秒"交上去，字幕用它校准语速
                self.emit({"type": "spoken", "chars": self._spoken_chars,
                           "seconds": seconds})
                self.emit({"type": "state", "state": "idle"})
        elif kind in ("audio_stop", "audio_error"):
            self.emit({"type": "state", "state": "idle"})
            if kind == "audio_error":
                # 扬声器打不开：这一轮剩下的声音播放器已自己作废（audio._broken），
                # 这里只说一句、把轮次收口，别让小人停在「正在说」（审查问题 18）
                self._turn_done = True
                self.emit({"type": "notice", "message": event.get("message", "")})
