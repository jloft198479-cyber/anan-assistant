"""上线前排查：按用户行为路线驱动真实桌宠入口，自动裁判状态不变量。

两条用法（都离线、只用临时数据目录，不碰真实 data/）：

    .venv\\Scripts\\python.exe tools\\audit_roam.py --routes
    .venv\\Scripts\\python.exe tools\\audit_roam.py --seeds 40 --steps 18

它做三件事：
1. 用真实的 `PetWindow` 入口（`_intake` / `_tag_clicked` / `_tag_removed` / `_switch_deck` /
   `_apply_prep` / `_handle` / `_submit_typed`）与真实 `PrepPanel` 状态机、真实 `Session`、
   真实 `prep.prepare`；只把窗口绘制、声音、模型这三层换成可控制时序的假实现。
2. 每一步后跑不变量裁判（四本账：当前、桌面清单、挂载版本、模型上下文）。
3. `--seeds` 随机漫游用户动作序列；失败序列自动最小化并记下动作串。

不变量编号对齐 `docs/排查方案-用户行为路线与不变量-2026-12-22.md`。
"""

from __future__ import annotations

import argparse
import os
import queue
import random
import shutil
import sys
import tempfile
import time
import traceback
from collections import deque
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 铁律：临时数据目录，绝不写真实 data/
_TMP_HOME = tempfile.mkdtemp(prefix="dh_roam_")
os.environ["DIGITAL_HUMAN_HOME"] = _TMP_HOME

from digital_human import prep, prep_ui, tags
from digital_human.config import Settings
from digital_human.pet import TAGS_REFRESH_S, PetWindow
from digital_human.prep import PrepNote, same_file
from digital_human.session import Session

FIXTURES = ROOT / "fixtures" / "demo_lesson"


# ---------- 无窗口的备课框：状态机是真的，绘制/建窗是假的 ----------

class _FakeWindow:
    def __init__(self, *_args, **_kwargs) -> None:
        self.hwnd = 1

    def destroy(self) -> None:
        pass


def _patch_headless_panel() -> None:
    prep_ui.LayeredWindow = _FakeWindow
    prep_ui.dropbox.attach = lambda *_a, **_k: (None, False)
    prep_ui.dropbox.detach = lambda *_a, **_k: None
    prep_ui.cursor_pos = lambda: (120, 120)
    prep_ui.virtual_screen_rect = lambda: (0, 0, 1920, 1080)
    prep_ui.PrepPanel._measure = lambda self: None
    prep_ui.PrepPanel._paint = lambda self: None


class FakeBar:
    """只记状态、不画：够真实桌宠的刷新路径用。"""

    def __init__(self) -> None:
        self.tags_row = None
        self.notices: list[str] = []
        self.base = ""
        self.state = "idle"
        self.answer = ("", "")
        self.refs = ""
        self.recording = False

    def set_tags(self, row) -> None:
        self.tags_row = row

    def tick(self, _now) -> None:
        pass

    def notice(self, text: str, **_kw) -> None:
        self.notices.append(text)

    def set_base(self, text: str, _tone=None) -> None:
        self.base = text

    def set_state(self, state: str, _now=None) -> None:
        self.state = state

    def set_answer(self, full: str, spoken="") -> None:
        self.answer = (full, spoken)

    def set_refs(self, text: str) -> None:
        self.refs = text

    def set_recording(self, on: bool) -> None:
        self.recording = bool(on)

    def feed_sentence(self, _text: str) -> None:
        pass

    def learn_rate(self, *_a) -> None:
        pass

    def heard_audio(self) -> bool:
        return True


# ---------- 假语音：语义照真实 PetVoice，时序由漫游器控制 ----------

class FakeVoice:
    """把 PetVoice 的装载 / 备课 / 提问门语义搬过来，但后台任务排进队列由测试决定何时完成。

    关键语义与 `voice.py` 对齐：
    - `_stamp` = (mtime, size, 这轮笔记 created)
    - `reuses`：正在读同一份未要求重读 → True；已读好且 stamp 没变 → True
    - `attach_lesson_file`：同路径版本变了要 reload；同池换文件留旧内容；池外清旧
    - `prepare`：正在备课时再来只提示不接活
    - `_ask_gate`：问 `Session.ask_gate()`，放行时补一句 failed_notice
    """

    def __init__(self, h: Harness) -> None:
        self.h = h
        self._settings = Settings()
        self.lesson = None
        self._loaded: str | None = None
        self._load_target: str | None = None
        self._loading = False
        self._load_epoch = 0
        self._reload = False
        self._loaded_stamp = None
        self._preparing = False
        self._prep_cancel = False
        self._failed = None
        self.produced: list[tuple[str, str, float, list[str], int]] = []
        self.fail_loads: set[str] = set()
        self.fail_prep_once = False
        self.context_sources: set[str] = set()
        self.asked: list[dict] = []
        self._recording = False
        self._mic_text = ""
        self._history: list[dict] = []

    # ---- 契约 ----
    def emit(self, event) -> None:
        self.h.pet._queue.put(event)

    def note_for(self, path: str) -> PrepNote | None:
        return self.h.pet._sess().note_for(path)

    def _stamp(self, path: str):
        try:
            stat = os.stat(path)
        except OSError:
            return None
        note = self.note_for(path)
        version = float(note.created) if note is not None else 0.0
        return (int(stat.st_mtime), int(stat.st_size), version)

    def _in_loaded_pool(self, path: str) -> bool:
        lesson = self.lesson
        if lesson is None:
            return False
        return any(
            item.get("path") and same_file(str(item["path"]), path)
            for item in lesson.sources
        )

    @property
    def preparing(self) -> bool:
        return self._preparing

    def reuses(self, path: str) -> bool:
        if self._loading:
            return path == self._load_target and not self._reload
        if path != self._loaded or self._loaded_stamp is None:
            return False
        stamp = self._stamp(path)
        return stamp is None or stamp == self._loaded_stamp

    def attach_lesson_file(self, path: str | None) -> None:
        if not path:
            return
        self._load_target = path
        stamp = self._stamp(path)
        same = path == self._loaded
        changed = same and stamp is not None and stamp != self._loaded_stamp
        if self._failed is not None and self._failed[0] == path and self._failed[1] == stamp:
            self.emit({"type": "lesson", "ok": False, "path": path})
            return
        if self._loading:
            if changed:
                self._reload = True
            return
        if same and not changed and self.lesson is not None:
            self.emit({
                "type": "lesson", "ok": True, "path": path,
                "version": self._loaded_stamp, "lesson": self.lesson,
            })
            return
        self._loading = True
        same_pool = self._in_loaded_pool(path)
        if not same and not same_pool:
            self.lesson = None
            self.context_sources = set()
        elif same:
            self._reload = True
        epoch = self._load_epoch
        self.h.schedule(lambda: self._load_job(epoch))

    def attach_lesson_folder(self, folder: str | None) -> None:
        self.attach_lesson_file(folder)

    def _load_job(self, epoch: int | None = None) -> None:
        def obsolete() -> bool:
            return epoch is not None and epoch != self._load_epoch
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
                if same and not reload and self.lesson is not None:
                    return
                if target in self.fail_loads or not os.path.exists(target):
                    if obsolete():
                        return
                    self._load_target = None
                    self._failed = (target, self._stamp(target))
                    if not same:
                        self.lesson = None
                        self.context_sources = set()
                        self._loaded = None
                        self._loaded_stamp = None
                    self.emit({"type": "lesson", "ok": False, "path": target})
                    self.emit({"type": "notice", "message": "课件没读进来，换一份试试"})
                    return
                note = self.note_for(target)
                picked: list[str] = []
                if note is not None:
                    for item in note.sources:
                        raw = item.get("path") or os.path.join(
                            note.folder, str(item.get("name") or "")
                        )
                        if raw and os.path.exists(str(raw)):
                            picked.append(str(raw))
                elif os.path.isdir(target):
                    # 没备过课的文件夹：真实 load_lesson 会扫整个文件夹（voice.py 先扫后挑）
                    for child in sorted(Path(target).iterdir()):
                        if child.is_file() and child.suffix.lower() in (
                            ".md", ".pptx", ".pdf", ".docx", ".html", ".htm",
                        ) and not child.name.startswith("坏"):
                            picked.append(str(child))
                elif not os.path.isdir(target):
                    # 没笔记：把桌上资料全部带上，再补当前这份（对齐真实 PetVoice）
                    desk = [str(raw) for raw in self.h.pet._sess().materials if os.path.exists(str(raw))]
                    if desk:
                        picked = list(desk)
                        if not any(same_file(raw, target) for raw in picked):
                            picked.insert(0, target)
                    else:
                        picked = [target]
                if note is not None and not os.path.isdir(target):
                    if not any(same_file(raw, target) for raw in picked):
                        picked.insert(0, target)
                if not picked and not os.path.isdir(target):
                    picked = [target]
                sources = [{"name": os.path.basename(p), "path": p} for p in picked]
                lesson = SimpleNamespace(
                    sources=sources,
                    page_count=len(sources),
                    title=os.path.basename(target),
                    page_for_edit=lambda p: p,
                    page_for_show=lambda p: p,
                )
                if obsolete():
                    return
                if self._load_target != target:
                    continue
                self._failed = None
                self.lesson = lesson
                self._loaded = target
                self._loaded_stamp = self._stamp(target)
                self.context_sources = set(picked)
                self.emit({
                    "type": "lesson", "ok": True, "path": target,
                    "version": self._loaded_stamp, "lesson": lesson,
                })
                if self._reload:
                    continue
                return
        finally:
            # 旧代次不在 finally 里 return（B012：会吞掉异常或把 continue 变成 return）：
            # 新代次顶部 `if obsolete(): return` 本来就会收掉旧循环。
            if epoch is None or epoch == self._load_epoch:
                self._loading = False
                if self._load_target and self._load_target != self._loaded:
                    self.attach_lesson_file(self._load_target)

    def detach_lesson(self) -> None:
        self._load_epoch += 1
        self._loading = False
        self._load_target = None
        self.lesson = None
        self._loaded = None
        self._loaded_stamp = None
        self._reload = False
        self._failed = None
        self.context_sources = set()

    def invalidate_loaded(self) -> None:
        self._loaded_stamp = None

    def prepare(self, path: str, files: list[str] | None = None,
                *, no_deck: bool = False) -> None:
        if self._preparing:
            self.emit({"type": "notice", "message": "正在备课，等它读完"})
            return
        self._preparing = True
        self._prep_cancel = False
        chosen = list(files) if files is not None else None
        started_seq = self.h.remove_seq

        def job() -> None:
            if self._prep_cancel:
                self._preparing = False
                self.emit({
                    "type": "prep", "ok": False, "cancelled": True,
                    "message": "备课已取消，清单还在，动了清单就重新读",
                })
                return
            if self.fail_prep_once:
                self.fail_prep_once = False
                self._preparing = False
                self.emit({"type": "prep", "ok": False, "message": "备课失败：资料里没找到能读的文字"})
                return
            try:
                note = prep.prepare(
                    path, files=chosen, settings=self._settings, no_deck=no_deck
                )
            except prep.PrepCancelled:
                self._preparing = False
                self.emit({
                    "type": "prep", "ok": False, "cancelled": True,
                    "message": "备课已取消，清单还在，动了清单就重新读",
                })
                return
            except Exception as exc:
                self._preparing = False
                self.emit({"type": "prep", "ok": False,
                           "message": f"备课失败：{exc}"})
                return
            self._preparing = False
            self.produced.append((
                note.main_file, note.folder, note.created,
                [str(item.get("path") or os.path.join(note.folder, str(item.get("name") or "")))
                 for item in note.sources],
                started_seq,
            ))
            self.emit({
                "type": "prep", "ok": True, "message": note.headline(),
                "main": note.main_file, "folder": note.folder, "note": note,
            })
            for item in note.warnings[:2]:
                self.emit({"type": "notice", "message": item})
            self.emit({"type": "prepared", "main": note.main_file, "folder": note.folder})

        self.h.schedule(job)

    def cancel_prepare(self) -> None:
        if self._preparing:
            self._prep_cancel = True

    def refresh_prompt(self) -> None:
        pass

    # ---- 提问 / 说话 ----
    def _ask_gate(self) -> str | None:
        blocked = self.h.pet._voice_gate()
        if blocked is None:
            notice = self.h.pet._sess().failed_notice()
            if notice:
                self.emit({"type": "notice", "message": notice, "seconds": 6.0, "limit": 60})
        return blocked

    def ask_text(self, text: str, page: int | None) -> bool:
        from digital_human import commands

        question = text.strip()
        if not question:
            return True
        command = commands.parse(question, typed=True)
        if command:
            self.emit({"type": "command", "name": command})
            return True
        blocked = self._ask_gate()
        if blocked is not None:
            self.emit({"type": "notice", "message": blocked})
            return False
        self.asked.append({
            "text": question,
            "page": page,
            "context": set(self.context_sources),
            "loaded": self._loaded,
            "materials": self.h.pet._sess().materials,
            "current": self.h.pet._sess().path,
            "window_file": self.h.pet._sess().window_file,
        })
        self.emit({"type": "state", "state": "thinking"})
        self.emit({"type": "state", "state": "idle"})
        return True

    def press(self) -> None:
        if self._recording:
            return
        blocked = self._ask_gate()
        if blocked is not None:
            self.emit({"type": "notice", "message": blocked})
            return
        self._recording = True
        self._mic_text = ""
        self.emit({"type": "state", "state": "listening"})

    def release(self, _page: int | None) -> None:
        if not self._recording:
            return
        self._recording = False
        if not self._mic_text:
            self.emit({"type": "state", "state": "idle"})
            self.emit({"type": "notice", "message": "按住再说一次"})
            return
        self._mic_text = ""
        self.emit({"type": "state", "state": "idle"})

    def speak(self, _text: str) -> None:
        pass

    def history(self) -> list[dict]:
        return list(self._history)

    def close(self) -> None:
        pass


# ---------- 漫游台 ----------

class Harness:
    def __init__(self, run_dir: Path, files: dict[str, str]) -> None:
        _patch_headless_panel()
        # 课件缓存按「文件名 + 内容摘要」认：不同目录里同名同内容的文件会共用旧缓存的
        # root 路径；每个漫游现场从干净的缓存开局，免得把别的现场当成这个现场的。
        from digital_human.config import lessons_dir
        shutil.rmtree(lessons_dir(), ignore_errors=True)
        lessons_dir().mkdir(parents=True, exist_ok=True)
        from digital_human import funnel
        peels = getattr(funnel, "_PEELS", None)
        if hasattr(peels, "clear"):
            peels.clear()
        self._checked_ids: set[int] = set()
        self.run_dir = Path(run_dir)
        self.files = dict(files)
        self.actions: list[tuple] = []
        self.violations: list[dict] = []
        self.bg: deque = deque()
        self.clock_offset = 0.0
        self.notices: list[str] = []
        self.expect_current: str | None = None
        # 桌面删除代次：删除前已经开跑、删完才回来的备课结果不算数（即使文件后来又打开）。
        self.remove_seq = 0
        # 窗口那边的事实：对齐真实监看线程的去重——同一份文件/同一页不重复报。
        self._win_file: str | None = None
        self._win_page_state: tuple[int | None, bool] = (None, False)
        self.pet = object.__new__(PetWindow)
        self._build_pet()
        self.voice = FakeVoice(self)
        self.pet._voice = self.voice
        self.pet._prep_panel = None

    def _build_pet(self) -> None:
        pet = self.pet
        pet._settings = Settings()
        pet._session = Session()
        pet._queue = queue.Queue()
        pet._voice = None
        pet._pending_file = None
        pet._file = None
        pet._page = None
        pet._showing = False
        pet._state = "idle"
        pet._notice = ""
        pet._notice_until = 0.0
        pet._face = ""
        pet._face_until = 0.0
        pet._busy_at = time.monotonic()
        pet._hello_done = True
        pet._quit_at = 0.0
        pet._quit_armed = 0.0
        pet._waiting_key = False
        pet._waiting_setup = False
        pet._dialog = None
        pet._menu = None
        pet._prep_panel = None
        pet._ask_box = None
        pet._answer_spoken = ""
        pet._bar = FakeBar()
        pet._dpi = 1.0
        pet._hot_down = False
        pet._level = 0.0
        pet._rms = None
        pet._level_at = 0.0
        pet._has_level = False
        pet._last_key = None
        pet._bounce_until = 0.0
        pet._prep_waiting = None
        pet._prep_files = None
        pet._prep_desk = None
        pet._prep_stale = False
        pet._intake_seq = 0
        pet._intake_done = 0
        pet._intake_held = {}
        pet._reprep_wait = None
        pet._tags_at = 0.0
        pet._open_now = []
        pet._text = ""
        pet._voice_history = []
        pet._stop = SimpleNamespace()
        pet._open_settings = lambda: None  # type: ignore[method-assign]

    # ---- 时钟 / 事件 ----
    def now(self) -> float:
        return time.monotonic() + self.clock_offset

    def schedule(self, fn) -> None:
        self.bg.append(fn)

    def record(self, invariant: str, message: str) -> None:
        self.violations.append({
            "invariant": invariant,
            "message": message,
            "steps": len(self.actions),
            "trace": list(self.actions[-8:]),
        })

    def pump(self, limit: int = 500) -> None:
        for _ in range(limit):
            try:
                event = self.pet._queue.get_nowait()
            except queue.Empty:
                return
            try:
                self.pet._handle(event)
            except Exception:
                self.record("CRASH", f"处理事件 {event!r} 抛异常：{traceback.format_exc(limit=3)}")
                return
        self.record("CRASH", "事件队列排不空（疑似事件循环）")

    def frame_tick(self) -> None:
        pet = self.pet
        now = self.now()
        panel = pet._prep_panel
        if panel is not None:
            try:
                closed, result = panel.poll(now)
            except Exception:
                self.record("CRASH", f"备课框 poll 抛异常：{traceback.format_exc(limit=3)}")
                return
            if panel.take_cancel() and pet._voice is not None:
                pet._voice.cancel_prepare()
            if result is not None:
                try:
                    pet._apply_prep(result)
                except Exception:
                    self.record("CRASH", f"_apply_prep 抛异常：{traceback.format_exc(limit=3)}")
            if closed:
                pet._prep_panel = None
        if pet._reprep_wait is not None and pet._state != "speaking":
            job, pet._reprep_wait = pet._reprep_wait, None
            try:
                pet._reprepare(job)
            except Exception:
                self.record("CRASH", f"_reprepare 抛异常：{traceback.format_exc(limit=3)}")
        if now - pet._tags_at >= TAGS_REFRESH_S:
            pet._tags_at = now
            pet._refresh_tags()
        self.pump()

    def advance(self, seconds: float = 2.5) -> None:
        self.clock_offset += seconds
        self.frame_tick()

    def run_bg(self, max_jobs: int = 20) -> None:
        for _ in range(max_jobs):
            if not self.bg:
                return
            job = self.bg.popleft()
            try:
                job()
            except Exception:
                self.record("CRASH", f"后台任务抛异常：{traceback.format_exc(limit=3)}")
            self.pump()

    def settle(self, rounds: int = 8) -> None:
        """把已经交出去的后台任务跑完、把排着队的备课放出来。"""
        for _ in range(rounds):
            progressed = False
            if self.bg:
                self.run_bg()
                progressed = True
            self.advance(2.1)
            if self.bg:
                self.run_bg()
                progressed = True
            if not self.bg and self.pet._queue.empty():
                panel = self.pet._prep_panel
                if panel is None or not getattr(panel, "_pending", object()):
                    if not progressed:
                        break

    def wait_intaked(self) -> None:
        """等拖入扫描线程回话（真实线程，只等它一个）。"""
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                event = self.pet._queue.get(timeout=0.02)
            except queue.Empty:
                if self.pet._intake_done >= self.pet._intake_seq:
                    return
                continue
            try:
                self.pet._handle(event)
            except Exception:
                self.record("CRASH", f"处理事件 {event!r} 抛异常：{traceback.format_exc(limit=3)}")
                return
            if isinstance(event, tuple) and event[0] == "intaked":
                self.pump()
                return

    # ---- 用户动作 ----
    def path_of(self, key: str) -> str:
        return str(self.run_dir / key)

    def _window_file_event(self, target: str | None) -> bool:
        """窗口文件真的变了才上报（真实 FileLatch 不会重复报同一份文件）。"""
        if target is None:
            if self._win_file is None:
                return False
        elif self._win_file is not None and same_file(target, self._win_file):
            return False
        self._win_file = target
        self.pet._queue.put(("file", target))
        if target is None:
            self._win_page_state = (None, False)
        return True

    def _window_page_event(self, page: int | None, showing: bool) -> bool:
        """页码/放映态真的变了才上报（真实监看按 (page, showing) 去重）。"""
        state = (page, showing)
        if self._win_page_state == state:
            return False
        self._win_page_state = state
        self.pet._queue.put(("page", page, showing))
        return True

    def act(self, action: tuple) -> None:
        self.actions.append(action)
        try:
            self._do(action)
        except Exception:
            self.record("CRASH", f"动作 {action!r} 抛异常：{traceback.format_exc(limit=4)}")
        self.pump()
        self.check_immediate()

    def _do(self, action: tuple) -> None:
        pet = self.pet
        name = action[0]
        if name == "drop":
            paths = [self.path_of(k) for k in action[1]]
            pet._intake(paths)
            self.wait_intaked()
        elif name == "advance":
            self.advance(action[1] if len(action) > 1 else 2.5)
        elif name == "bg":
            self.run_bg(1)
        elif name == "settle":
            self.settle()
        elif name == "tag":
            target = self.path_of(action[1])
            sess = pet._sess()
            deck = pet._current_deck()
            if not sess.locked and not (deck and same_file(target, deck)):
                self.expect_current = target
            pet._tag_clicked(target)
        elif name == "remove":
            target = self.path_of(action[1])
            if self.expect_current and same_file(self.expect_current, target):
                self.expect_current = None
            # 删过资料之后，删除前开跑/产出的旧笔记都不再算数（会话里已清账）
            self.remove_seq += 1
            self.voice.produced.clear()
            pet._tag_removed(target)
        elif name == "choose":
            panel = pet._prep_panel
            if panel is None or not panel.alive:
                return
            target = self.path_of(action[1])
            row = next((r for r in panel._rows if same_file(r.path, target)), None)
            if row is not None:
                if not pet._sess().locked:
                    self.expect_current = target
                panel._choose(row)
                self.frame_tick()
        elif name == "ask":
            pet._submit_typed(action[1])
        elif name == "mic":
            pet._press()
            self.voice._mic_text = action[1]
            pet._release()
        elif name == "file":
            target = self.path_of(action[1])
            if self._window_file_event(target):
                self.expect_current = target
        elif name == "close_file":
            self._window_file_event(None)
        elif name == "show":
            target = self.path_of(action[1])
            changed_file = self._window_file_event(target)
            changed_page = self._window_page_event(1, True)
            if changed_file or changed_page:
                self.expect_current = target
            self.pump()
        elif name == "page":
            if self._win_file is not None:
                self._window_page_event(action[1], True)
        elif name == "hide":
            self._window_page_event(None, False)
        elif name == "cmd":
            if action[1] == "forget":
                # /重来 会主动丢掉旧笔记再重读，历史产出不再要求还挂在账上
                self.voice.produced.clear()
                self.expect_current = None
            pet._run_command(action[1])
        elif name == "state":
            pet._queue.put({"type": "state", "state": action[1]})
        elif name == "panel_add":
            if pet._prep_panel is not None and pet._prep_panel.alive:
                pet._prep_panel.add([self.path_of(k) for k in action[1]])
        elif name == "fail_prep":
            self.voice.fail_prep_once = True
        elif name == "fail_load":
            self.voice.fail_loads.add(self.path_of(action[1]))
        elif name == "save_load":
            self.voice.fail_loads.discard(self.path_of(action[1]))
        elif name == "panel_close":
            if pet._prep_panel is not None:
                pet._prep_panel.close()
                self.frame_tick()
        else:
            raise ValueError(f"未知动作 {name}")

    # ---- 不变量裁判 ----
    def _allowed(self) -> set[str]:
        sess = self.pet._sess()
        allowed = set(sess.materials)
        if sess.path:
            allowed.add(sess.path)
        if sess.window_file:
            allowed.add(sess.window_file)
        return allowed

    def _in_allowed(self, path: str, allowed: set[str]) -> bool:
        return any(same_file(path, item) for item in allowed)

    def check_immediate(self) -> None:
        """任何时刻都必须成立的（用户此刻问一句，不能答错资料）。"""
        sess = self.pet._sess()
        # I6 清单不去重：同一份在桌上出现两次
        mats = list(sess.materials)
        for i, left in enumerate(mats):
            for right in mats[i + 1:]:
                if same_file(left, right):
                    self.record("I6", f"桌上同一份文件出现两次：{left}")
                    break
        # I4 刚被问出去的题，模型上下文里不许有已经不在桌上的文件
        voice = self.voice
        if voice.asked and id(voice.asked[-1]) not in self._checked_ids:
            last = voice.asked[-1]
            self._checked_ids.add(id(last))
            if True:
                allowed = set(last["materials"])
                if last["current"]:
                    allowed.add(last["current"])
                if last.get("window_file"):
                    allowed.add(last["window_file"])
                bad = [p for p in last["context"] if not self._in_allowed(p, allowed)]
                if bad:
                    self.record(
                        "I4",
                        "提问被受理时模型上下文里有桌上没有的文件："
                        + "、".join(Path(p).name for p in sorted(bad))
                        + f"（问的是「{last['text']}」，当前={Path(last['current']).name if last['current'] else '无'}）",
                    )

    def check_settled(self) -> None:
        pet = self.pet
        sess = pet._sess()
        voice = self.voice
        # 先让标签条按桌面对一遍（真实程序里一秒兜底一次）
        pet._refresh_tags()

        # I8 不悬挂：后台都跑完了还停在 loading / preparing
        if sess.status == "loading" or sess.loading:
            self.record("I8", f"后台已结束但会话仍停在 loading（当前={sess.path}）")
        if voice._loading:
            self.record("I8", "后台已结束但语音仍停在 loading")
        if voice._preparing:
            self.record("I8", "后台已结束但语音仍在备课")

        # I1 老师最后一次点选/打开的当前，不许被后台备课/自动流程改走
        if self.expect_current and not sess.locked and sess.path:
            still_relevant = any(same_file(self.expect_current, m) for m in sess.materials)
            if not still_relevant and sess.window_file:
                still_relevant = same_file(self.expect_current, sess.window_file)
            if still_relevant and not same_file(sess.path, self.expect_current):
                self.record(
                    "I1",
                    f"老师最后指向的是《{Path(self.expect_current).name}》，当前却变成了《{Path(sess.path).name}》",
                )
        # I1 标签条 = 清单（唯一真源）
        row = pet._bar.tags_row
        expected = tags.row(sess.materials, pet._current_deck())
        if row is not None and row.key() != expected.key():
            self.record(
                "I1",
                f"标签条与桌面清单不一致：条上={[t.full for t in row.tags]} 应={[t.full for t in expected.tags]}",
            )
        # 备课框行 = 清单
        panel = pet._prep_panel
        if panel is not None and panel.alive:
            names = [row.path for row in panel._rows]
            if [os.path.normcase(os.path.abspath(p)) for p in names] != [
                os.path.normcase(os.path.abspath(p)) for p in sess.materials
            ]:
                self.record("I1", f"备课框行与桌面清单不一致：框里 {names} vs 清单 {list(sess.materials)}")

        # I2 会话说当前已就绪，语音手里却什么也没挂（提问会被当通用问答）
        if sess.status == "ready" and sess.path and voice.lesson is None:
            self.record(
                "I2",
                f"会话显示《{Path(sess.path).name}》已就绪，语音却没挂任何内容（提问会退化成通用问答）",
            )
        # I2 挂载与最新笔记一致
        lesson = sess.loaded_lesson
        if sess.status == "ready" and lesson is not None:
            sources = [str(item.get("path")) for item in getattr(lesson, "sources", [])]
            if sess.path:
                covered = sess.loaded_path and same_file(sess.loaded_path, sess.path)
                covered = covered or any(same_file(src, sess.path) for src in sources)
                if not covered and not os.path.isdir(str(sess.loaded_path or "")):
                    self.record(
                        "I2",
                        f"当前是《{Path(sess.path).name}》，但挂载内容里没有它（loaded={sess.loaded_path}，来源={[Path(s).name for s in sources]}）",
                    )
            note = sess.note_for(sess.path) if sess.path else (
                sess.note_for(sess.loaded_path) if sess.loaded_path else None
            )
            if note is not None and sess.loaded_version is not None:
                if abs(float(sess.loaded_version[2]) - float(note.created)) > 1e-6:
                    self.record(
                        "I2",
                        f"挂着的是旧版本内容：loaded_version.created={sess.loaded_version[2]}，最新笔记={note.created}（当前={Path(sess.path).name if sess.path else '无'}）",
                    )

        # I2 备好了却说没备：成功产出的最新笔记必须进了账（除非桌上已清空）
        # 只查「桌上还认的」产出：读的期间被删掉/换走的旧笔记本来就该被丢弃，不算被吞
        allowed = self._allowed()
        valid = [
            entry for entry in voice.produced
            if entry[4] >= self.remove_seq
            and (not entry[3] or all(self._in_allowed(src, allowed) for src in entry[3]))
            and (entry[0] is None or self._in_allowed(entry[0], allowed) or os.path.isdir(str(entry[0])))
        ]
        if valid and sess.materials:
            latest_created = valid[-1][2]
            stored = [float(getattr(note, "created", 0.0)) for note in getattr(sess, "_notes", {}).values()]
            if not any(created >= latest_created - 1e-6 for created in stored):
                self.record(
                    "I2",
                    f"备课成功产出了笔记（{latest_created:.3f}），但会话里没这笔账（已有笔记 {stored}）；学生看到「已备好」，实际笔记被吞了",
                )

        # I3 模型上下文与最新笔记一致（只在不处于装载中时严查）
        if sess.status == "ready" and not sess.loading and voice.lesson is not None:
            allowed = self._allowed()
            bad = [p for p in voice.context_sources if not self._in_allowed(p, allowed)]
            if bad:
                self.record(
                    "I3",
                    "模型上下文里留着桌上没有的文件：" + "、".join(Path(p).name for p in sorted(bad)),
                )
            note = sess.note_for(sess.path) if sess.path else None
            if note is not None:
                note_paths = set()
                for item in note.sources:
                    raw = item.get("path") or os.path.join(note.folder, str(item.get("name") or ""))
                    if raw:
                        note_paths.add(str(raw))
                ctx = set(voice.context_sources)
                if note_paths and not all(any(same_file(a, b) for b in ctx) for a in note_paths):
                    self.record(
                        "I3",
                        "模型上下文缺最新笔记里的资料：缺 "
                        + "、".join(Path(p).name for p in sorted(note_paths) if not any(same_file(p, b) for b in ctx)),
                    )
            elif sess.materials and not voice._loading:
                # 没有可用的备课笔记：挂载内容得把桌上的文件都带上，不能只挂当前一份
                missing = [m for m in sess.materials if not any(same_file(m, c) for c in voice.context_sources)]
                if missing:
                    self.record(
                        "I3",
                        "没有备课笔记，模型上下文缺桌上的资料：缺 "
                        + "、".join(Path(p).name for p in missing),
                    )

        # I4 桌上笔记/挂载里不许留已移出桌面的文件
        notes = getattr(sess, "_notes", {})
        for anchor, note in notes.items():
            if sess.materials and not any(same_file(anchor, m) for m in sess.materials):
                if not os.path.isdir(str(anchor)) and not (sess.path and same_file(anchor, sess.path)):
                    # 锚点自身已经不在桌上（已被删除的那份笔记还留着）
                    self.record("I4", f"已移出桌面的文件还留着笔记：{Path(str(anchor)).name}")
                    continue
            allowed = self._allowed()
            stale = []
            for item in note.sources:
                raw = item.get("path") or os.path.join(note.folder, str(item.get("name") or ""))
                if raw and not self._in_allowed(str(raw), allowed):
                    stale.append(str(raw))
            if stale:
                self.record(
                    "I4",
                    "笔记还引用着桌上没有的文件："
                    + "、".join(Path(p).name for p in sorted(stale)),
                )

        # I5 提问门与状态一致
        gate = sess.ask_gate()
        if sess.path:
            if sess.status == "ready" and gate is not None:
                self.record("I5", f"内容已就绪却挡着不让问：{gate}")
            if sess.status == "loading" and gate is None:
                self.record("I5", "正在读却放行提问")
            if sess.status == "failed" and (gate is not None or not sess.failed_notice()):
                self.record("I5", "读不上时没有按约定放行并提示")


# ---------- 演示文件 ----------

def make_files(run_dir: Path) -> dict[str, str]:
    """造一摊小文件：两份 md、一份真 pptx（fixture 拷贝）、一份坏 pptx。"""
    run_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    for name, body in {
        "A.md": "# 甲文件\n\n甲文件专属内容：苹果派的做法。\n",
        "B.md": "# 乙文件\n\n乙文件专属内容：香蕉船的来历。\n",
        "C.md": "# 丙文件\n\n丙文件专属内容：樱桃蛋糕的配方。\n",
    }.items():
        path = run_dir / name
        path.write_text(body, encoding="utf-8")
        files[name] = str(path)
    deck_src = FIXTURES / "函数的极限.pptx"
    if deck_src.exists():
        shutil.copy2(deck_src, run_dir / "函数的极限.pptx")
        files["函数的极限.pptx"] = str(run_dir / "函数的极限.pptx")
    bad = run_dir / "坏文件.pptx"
    bad.write_bytes(b"this is not a real pptx")
    files["坏文件.pptx"] = str(bad)
    pdf_src = FIXTURES / "函数的极限.pdf"
    if pdf_src.exists():
        shutil.copy2(pdf_src, run_dir / "函数的极限.pdf")
        files["函数的极限.pdf"] = str(run_dir / "函数的极限.pdf")
    return files


def new_harness(root: Path, name: str) -> Harness:
    run_dir = root / name
    files = make_files(run_dir)
    return Harness(run_dir, files)


# ---------- 固定剧本（路线） ----------

def run_routes(root: Path) -> list[Harness]:
    results: list[Harness] = []

    def case(name: str, actions: list[tuple]) -> Harness:
        h = new_harness(root, name)
        for act in actions:
            h.act(act)
        h.act(("settle",))
        h.check_settled()
        results.append(h)
        return h

    # R2/R3 主路线：先 A 再 B，备好问 B（2026-12-22 已修的 bug 不再复现）
    case("R3-先A后B", [
        ("drop", ("A.md",)), ("settle",), ("ask", "甲文件讲什么"),
        ("drop", ("B.md",)), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R3 备好后删一份补充资料，立刻问（还没重备完）
    case("R3-删补充资料立刻问", [
        ("drop", ("A.md", "B.md")), ("settle",), ("ask", "乙文件讲什么"),
        ("remove", "B.md"), ("ask", "乙文件讲什么"), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R3 备好后删当前主件，立刻问 / 备完再问
    case("R3-删当前主件", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("remove", "A.md"), ("ask", "乙文件讲什么"), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R2 备课时删资料、且这一轮备课失败：失败后旧笔记还在不在
    case("R2-备课时删资料且备课失败", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("drop", ("C.md",)), ("advance", 2.5), ("fail_prep",), ("bg",),
        ("remove", "B.md"), ("bg",), ("settle",), ("ask", "乙文件讲什么"),
    ])
    case("R2-备课中删资料且这轮失败", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("drop", ("C.md",)), ("advance", 2.5), ("fail_prep",),
        ("remove", "B.md"), ("bg",), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R4 正在备课时打开了别的课件放映：备好的笔记会不会被吞
    case("R4-备课时放映别的课件", [
        ("drop", ("A.md", "B.md")), ("advance", 2.5),
        ("show", "函数的极限.pptx"), ("settle",),
        ("hide",), ("close_file",), ("tag", "A.md"), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R6 拖坏 pptx 当主件：失败提示 + 之后还能不能正常问 A
    case("R6-坏文件", [
        ("drop", ("坏文件.pptx",)), ("settle",), ("ask", "这一页讲什么"),
        ("drop", ("A.md",)), ("settle",), ("ask", "甲文件讲什么"),
    ])
    # R4 放映中切当前 / 点标签被锁
    case("R4-放映切当前", [
        ("drop", ("函数的极限.pptx", "A.md")), ("settle",),
        ("show", "A.md"), ("tag", "函数的极限.pptx"), ("tag", "A.md"),
        ("page", 2), ("ask", "这一页讲什么"), ("hide",), ("ask", "甲文件讲什么"),
    ])
    # R5 备课时提问排队 / 说话中删资料
    case("R5-备课时提问与说话中删资料", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("drop", ("A.md", "B.md")), ("state", "speaking"), ("remove", "B.md"),
        ("ask", "刚才那题"), ("state", "idle"), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R3 删光再拖回来
    case("R3-删光再拖回", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("remove", "A.md"), ("remove", "B.md"), ("settle",),
        ("ask", "甲文件讲什么"),
        ("drop", ("A.md",)), ("settle",), ("ask", "甲文件讲什么"),
    ])
    # R5 /重来
    case("R5-重来命令", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("show", "A.md"), ("cmd", "forget"), ("settle",), ("ask", "甲文件讲什么"),
    ])
    # R1/R2 面板里点行换当前、面板直接拖入
    case("R2-备课框路径", [
        ("drop", ("A.md",)), ("settle",),
        ("panel_add", ("B.md",)), ("settle",),
        ("choose", "B.md"), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R8 打开-拖入-放映组合
    case("R4-先放后拖新资料", [
        ("drop", ("函数的极限.pptx",)), ("settle",),
        ("show", "函数的极限.pptx"), ("page", 2),
        ("drop", ("A.md",)), ("settle",),
        ("page", 3), ("ask", "这一页讲什么"), ("hide",), ("settle",),
    ])
    # R4 打开/放映一份不在桌上的课件：桌上已拖的资料还能不能被答到
    case("R4-另开一份课件丢了桌上资料", [
        ("drop", ("A.md",)), ("settle",),
        ("file", "函数的极限.pptx"), ("settle",), ("ask", "甲文件讲什么"),
    ])
    # R5 备课时点了另一份：备完后当前被抢回主讲件
    case("R5-备课时点另一份被抢回", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("drop", ("C.md",)), ("advance", 2.5), ("choose", "B.md"), ("settle",),
    ])
    # R2 备课时又拖进一份、下一轮已排队，此时点一下列表另一份把排队顶掉
    case("R2-排队备课被点击顶掉", [
        ("drop", ("A.md",)), ("bg",), ("advance", 2.1),
        ("drop", ("函数的极限.pptx",)), ("bg",),
        ("choose", "函数的极限.pptx"), ("settle",), ("ask", "甲文件讲什么"),
    ])
    # R3 上一轮重备失败时新拖进来的资料：还自动备课吗
    case("R3-重备失败后新拖资料没人读", [
        ("drop", ("坏文件.pptx",)), ("drop", ("C.md",)), ("remove", "C.md"),
        ("drop", ("A.md", "B.md")), ("settle",), ("ask", "乙文件讲什么"),
    ])
    # R3 说话中把桌上删光：答完会不会把删掉的文件又备回来
    case("R3-说话中删光又复活", [
        ("drop", ("A.md", "函数的极限.pptx")), ("settle",),
        ("state", "speaking"), ("remove", "A.md"), ("remove", "函数的极限.pptx"),
        ("state", "idle"), ("settle",), ("ask", "这一页讲什么"),
    ])
    # R3 删掉桌上最后一份资料（当前是另外打开的课件，不在清单里）
    case("R3-删最后补充卸了打开课件", [
        ("file", "函数的极限.pptx"), ("drop", ("A.md",)), ("settle",),
        ("remove", "A.md"), ("settle",), ("ask", "这一页讲什么"),
    ])
    # R5 放映中 /重来 后新备的笔记被吞
    case("R5-放映中重来丢笔记", [
        ("show", "函数的极限.pptx"), ("drop", ("B.md",)),
        ("cmd", "forget"), ("settle",), ("hide",), ("ask", "乙文件讲什么"),
    ])
    # 复审补漏 B13：打开/放映的课件还在读时，把桌上最后一份资料删掉
    case("R3-加载中删光资料卡在读", [
        ("drop", ("A.md",)), ("settle",),
        ("show", "函数的极限.pptx"), ("remove", "A.md"),
        ("settle",), ("ask", "这一页讲什么"),
    ])
    # 复审补全 B5：备课时另外打开一份文件，备完当前也会被抢回主讲件
    case("R5-备课时另开文件抢回当前", [
        ("drop", ("A.md", "B.md")), ("settle",),
        ("drop", ("C.md",)), ("advance", 2.5),
        ("file", "函数的极限.pptx"), ("bg",), ("settle",),
    ])
    # 复审补全 B1：换过当前再删资料，重备成功后旧笔记仍残留被删文件
    case("R2-重备成功旧笔记残留被删", [
        ("drop", ("A.md", "B.md", "C.md")), ("settle",),
        ("tag", "C.md"), ("remove", "B.md"), ("settle",),
    ])
    return results


# ---------- 随机漫游 ----------

FILE_KEYS = ["A.md", "B.md", "C.md", "函数的极限.pptx", "坏文件.pptx"]
DECK_KEYS = ["函数的极限.pptx"]
QUERIES = ["甲文件讲什么", "乙文件讲什么", "丙文件讲什么", "这一页讲什么", "刚才那题"]


def pick_action(rng: random.Random, h: Harness) -> tuple | None:
    """按当前真实状态挑一个用户动作：标签/删资料只能点桌上真有的。"""
    sess = h.pet._sess()
    mats = [os.path.basename(p) for p in sess.materials]
    panel = h.pet._prep_panel
    panel_rows = [os.path.basename(r.path) for r in panel._rows] if (panel is not None and panel.alive) else []
    roll = rng.random() * 100
    if roll < 22:
        k = rng.choice(FILE_KEYS)
        keys = (k,) if rng.random() < 0.7 else (k, rng.choice(FILE_KEYS))
        return ("drop", keys)
    if roll < 28:
        if mats:
            return ("tag", rng.choice(mats))
        return ("advance", 0.5)
    if roll < 37:
        if mats:
            return ("remove", rng.choice(mats))
        return ("advance", 0.5)
    if roll < 42:
        if panel_rows:
            return ("choose", rng.choice(panel_rows))
        return ("ask", rng.choice(QUERIES))
    if roll < 56:
        return ("ask", rng.choice(QUERIES))
    if roll < 66:
        return ("advance", rng.choice([0.5, 2.1, 2.5]))
    if roll < 74:
        return ("bg",)
    if roll < 80:
        return ("show", rng.choice(DECK_KEYS))
    if roll < 83:
        return ("file", rng.choice(DECK_KEYS))
    if roll < 85:
        return ("close_file",)
    if roll < 88:
        return ("page", rng.choice([1, 2, 3]))
    if roll < 90:
        return ("hide",)
    if roll < 92:
        return ("cmd", "forget")
    if roll < 94:
        return ("state", rng.choice(["speaking", "idle"]))
    if roll < 95.5:
        return ("fail_prep",)
    if roll < 97:
        return ("panel_add", (rng.choice(FILE_KEYS),))
    if roll < 98:
        return ("panel_close",)
    return ("settle",)


def replay(root: Path, name: str, actions: list[tuple]) -> Harness:
    h = new_harness(root, name)
    for act in actions:
        # 最小化删动作后，后面的点标签/删资料可能已失去前提：当它不存在
        if act[0] in ("tag", "remove"):
            mats = [os.path.basename(p) for p in h.pet._sess().materials]
            if act[1] not in mats:
                continue
        if act[0] == "choose":
            panel = h.pet._prep_panel
            if panel is None or not panel.alive:
                continue
        h.act(act)
    h.act(("state", "idle"))
    h.act(("settle",))
    h.check_settled()
    return h


def _norm(message: str) -> str:
    import re
    return re.sub(r"\d+(\.\d+)?", "#", message.split("；")[0])[:48]


def signature(h: Harness) -> tuple:
    if not h.violations:
        return ()
    first = h.violations[0]
    return (first["invariant"], _norm(first["message"]))


def minimize(root: Path, actions: list[tuple], target_sig: tuple) -> list[tuple]:
    """删掉不影响复现的动作，留下最短剧本。"""
    cur = list(actions)
    changed = True
    while changed and len(cur) > 2:
        changed = False
        for i in range(len(cur)):
            trial = cur[:i] + cur[i + 1:]
            if signature(replay(root, "min_try", trial)) == target_sig:
                cur = trial
                changed = True
                break
    return cur


def fmt_actions(actions: list[tuple]) -> str:
    parts = []
    for act in actions:
        if act[0] == "drop":
            parts.append("拖入[" + ",".join(act[1]) + "]")
        elif act[0] in ("tag", "remove", "show", "file", "choose"):
            parts.append(f"{act[0]}({act[1]})")
        elif act[0] == "ask":
            parts.append(f"问「{act[1]}」")
        elif act[0] == "advance":
            parts.append(f"等{act[1]}秒")
        elif act[0] == "bg":
            parts.append("后台完成一步")
        elif act[0] == "settle":
            parts.append("等全部完成")
        elif act[0] == "state":
            parts.append(f"状态={act[1]}")
        else:
            parts.append(str(act))
    return " → ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--routes", action="store_true", help="跑固定路线剧本")
    parser.add_argument("--seeds", type=int, default=0, help="随机漫游种子数")
    parser.add_argument("--steps", type=int, default=18, help="每个种子动作步数")
    parser.add_argument("--start", type=int, default=1, help="起始种子")
    parser.add_argument("--minimize", action="store_true", help="最小化失败序列")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="dh_roam_runs_"))
    total_violations = 0
    try:
        if args.routes:
            print("== 固定路线剧本 ==")
            for h in run_routes(root):
                tag = "OK" if not h.violations else f"{len(h.violations)} 处违反"
                print(f"- {h.run_dir.name}: {tag}")
                for v in h.violations:
                    total_violations += 1
                    print(f"    [{v['invariant']}] {v['message']}")
                    print(f"    剧本: {fmt_actions(h.actions)}")
        if args.seeds:
            print(f"== 随机漫游：{args.seeds} 个种子 × {args.steps} 步 ==")
            seen: dict[tuple, dict] = {}
            for seed in range(args.start, args.start + args.seeds):
                rng = random.Random(seed)
                h = new_harness(root, f"seed_{seed}")
                actions = []
                for _ in range(args.steps):
                    act = pick_action(rng, h)
                    if act is None:
                        continue
                    h.act(act)
                    actions.append(act)
                h.act(("state", "idle"))
                h.act(("settle",))
                h.check_settled()
                if not h.violations:
                    continue
                total_violations += len(h.violations)
                first = h.violations[0]
                key = (first["invariant"], _norm(first["message"]))
                if key in seen:
                    seen[key]["count"] += 1
                    continue
                short = minimize(root, [a for a in actions if a], signature(h)) if args.minimize else actions
                seen[key] = {
                    "count": 1, "seed": seed, "violation": first,
                    "actions": short, "all": h.violations,
                }
                print(f"[seed {seed}] {first['invariant']}: {first['message']}")
                if args.minimize:
                    print(f"  最短剧本: {fmt_actions(short)}")
            print(f"独立问题 {len(seen)} 类；共命中 {total_violations} 次")
            for k, info in seen.items():
                print(f"  ×{info['count']} seed={info['seed']} [{k[0]}] {info['violation']['message'][:90]}")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(_TMP_HOME, ignore_errors=True)
    return 0 if total_violations == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())