"""离线验收：8 条自动项。人工 5 条只打印操作说明，不伪造 PASS。

跑法：`.venv\\Scripts\\python.exe tools\\accept_all.py --offline`
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

# 验收不往老师真实的 data/ 里写：课程记录、清单都落在临时目录里
os.environ["DIGITAL_HUMAN_HOME"] = tempfile.mkdtemp(prefix="digital-human-accept-all-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import digital_human.pet as pet_module
from digital_human.config import Settings
from digital_human.lesson import ChunkRecord, Lesson, SlideRecord, page_text
from digital_human.orchestrator import Orchestrator
from digital_human.pet import PetWindow
from digital_human.session import Session

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, note: str = "") -> None:
    RESULTS.append((name, bool(ok), note))


class _SilentTask:
    async def push(self, _text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def audio(self):
        if False:
            yield None


class SilentTts:
    def open(self, **_kwargs):
        return _SilentTask()


class FailingTask(_SilentTask):
    async def push(self, _text: str) -> None:
        raise RuntimeError("tts down")


class FailingTts:
    def open(self, **_kwargs):
        return FailingTask()


class LongLlm:
    def __init__(self, text: str) -> None:
        self.text = text
        self.messages: list[dict] = []

    async def stream(self, messages, *, max_tokens: int = 300):
        self.messages = messages
        for index in range(0, len(self.text), 5):
            yield self.text[index : index + 5]


def make_lesson() -> Lesson:
    slides = [
        SlideRecord(index=1, title="第一页", text="极限是无限靠近。", show_index=1),
        SlideRecord(index=2, title="第二页", text="这一页讲求极限的方法。", show_index=2),
    ]
    chunks = [
        ChunkRecord(id=1, page=1, source="第 1 张", text="极限是无限靠近。"),
        ChunkRecord(id=2, page=2, source="第 2 张", text="这一页讲求极限的方法。"),
    ]
    return Lesson(
        lesson_id="accept", title="验收课", root="", pdf_path=None, mode="text",
        slides=slides, chunks=chunks, sources=[],
    )


def _orch(llm=None, tts=None) -> tuple[Orchestrator, list[dict]]:
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True, cross_page=True),
        asr=None,  # type: ignore[arg-type]
        llm=llm or LongLlm("极限是无限靠近。"),
        tts=tts or SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    return orchestrator, events


def _pet_for_entry() -> PetWindow:
    """半构造一只桌宠：只带入口路径要用的字段，不建窗口。"""
    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._pending_file = None
    pet._file = None
    pet._showing = False
    pet._page = None
    pet._state = "idle"
    pet._bounce_until = 0.0
    pet._face = ""
    pet._face_until = 0.0
    pet._last_key = None
    pet._intake_seq = 0
    pet._intake_done = 0
    pet._intake_held = {}
    pet._show_notice = lambda *args, **kwargs: None
    pet._beep = lambda *args, **kwargs: None
    pet._available = lambda: {}
    pet._open_prep_panel = lambda: None      # 入口之后的面板不在离线验收里建窗
    pet._refresh_tags = lambda: None
    import queue

    pet._queue = queue.Queue()               # 扫描结果从后台线程经它交回（审查问题 20）
    return pet


def auto_a1_drop() -> None:
    """拖入走 `_intake`（真实入口），不是直接调 `_load_current`。"""
    pet = _pet_for_entry()
    attached: list[str] = []
    pet._voice = SimpleNamespace(
        reuses=lambda path: False, attach_lesson_file=attached.append
    )
    path = str(Path("fixtures/demo_lesson/函数的极限.pptx").resolve())
    pet._intake([path])
    # 扫描在后台线程（审查问题 20）：等它把结果交回来、走完界面那一步再断言
    import queue as _queue

    verdict = pet._queue.get(timeout=10.0)
    assert verdict[0] == "intaked", f"后台没交回扫描结果：{verdict!r}"
    pet._apply_intake(verdict[1])
    sess = pet._sess()
    entered = sess.path == path and attached == [path] and sess.status == "loading"
    sess.mark_loaded(path, (1, 2, 3.0), SimpleNamespace(title="验收课"))
    check("A1 拖入即答",
          entered and sess.ask_gate() is None,
          f"current={Path(sess.path or '').name} attach={len(attached)} gate={sess.ask_gate()}")


def auto_a2_blank_desk() -> None:
    """开机是白纸（D13 退出即清）：没有"上次那一课"，桌宠身上不挂任何文件。"""
    pet = _pet_for_entry()
    pet._voice = None
    sess = pet._sess()
    check("A2 开机白纸",
          not sess.path and not pet._pending_file and not sess.prepared,
          f"current={Path(sess.path or '').name} pending={Path(pet._pending_file or '').name}")


def auto_a3_tag() -> None:
    """点标签走 `_switch_deck`（真实入口），不是直接改 Session。"""
    pet = _pet_for_entry()
    a = str(Path("fixtures/demo_lesson/函数的极限.pptx").resolve())
    b = str(Path("fixtures/demo_lesson/常见错误提醒.md").resolve())
    attached: list[str] = []
    lesson = SimpleNamespace(sources=[{"path": b}])
    pet._voice = SimpleNamespace(
        reuses=lambda path: False, attach_lesson_file=attached.append, lesson=lesson
    )
    version = (1, 2, 3.0)
    sess = pet._sess()
    sess.pin(a)
    sess.begin_loading(a)
    sess.mark_loaded(a, version, lesson)
    pet._switch_deck(b)
    check("A3 点标签即答",
          sess.path == b and sess.loaded_version == version and attached == [],
          f"current={Path(sess.path or '').name} attach={len(attached)}")


def auto_a6_mouth() -> None:
    """长回答一口气念完（D27）：口播 = 整段答案，没有字数闸。"""
    orchestrator, events = _orch(LongLlm("极限是无限靠近，" * 200))
    asyncio.run(orchestrator.ask("完整讲讲", 1))
    end = next(event for event in events if event["type"] == "turn_end")
    check("A6 长回答一口气念完",
          end.get("truncated") is False and "has_more" not in end
          and end["spoken"] == end["answer"] and len(end["answer"]) > 600,
          f"answer={len(end['answer'])} spoken={len(end['spoken'])}")


def auto_a7_no_budget() -> None:
    """口播预算这套机制整条不在了：没有 `_spoken_limit`、没有「接着讲」、设置项也没了。

    留着任何一件，长回答都还会在某一句被静悄悄掐掉，而老师手上没有按钮可以把它请回来。
    """
    gone = (
        not hasattr(Orchestrator, "_spoken_limit")
        and not hasattr(Orchestrator, "continue_speech")
        and not hasattr(Settings(mock=True), "max_spoken_chars")
    )
    check("A7 口播没有字数闸", gone, "预算/续播/设置项三处都已拆干净" if gone else "还有残留")


def auto_a8_close() -> None:
    session = Session()
    path = str(Path("fixtures/demo_lesson/函数的极限.pptx").resolve())
    lesson = SimpleNamespace(title="验收课")
    session.pin(path)
    session.begin_loading(path)
    session.mark_loaded(path, (1, 2, 3.0), lesson)
    session.set_page(3)
    session.watch(None, False)
    session.set_page(None)
    check("A8 关文档不丢当前",
          session.path == path and session.page is None
          and session.status == "ready" and session.ask_gate() is None,
          f"current={Path(session.path or '').name} page={session.page}")


def auto_s1_voice_fail() -> None:
    orchestrator, events = _orch(LongLlm("这一页讲极限。"), FailingTts())
    asyncio.run(orchestrator.ask("这一页讲什么", 1))
    end = next((event for event in events if event["type"] == "turn_end"), None)
    notice = any(event["type"] == "notice" and "语音合成失败" in event.get("message", "")
                 for event in events)
    check("S1 合成失败不静默", end is not None and bool(end.get("answer")) and notice,
          f"answer={bool(end and end.get('answer'))} notice={notice}")


def auto_s4_ask_page() -> None:
    """屏幕停在第 1 页、老师嘴上问第 2 页：必须现取第 2 页，不能直接传 page=2。"""
    llm = LongLlm("第二页讲求极限的方法。")
    orchestrator, _events = _orch(llm)
    asyncio.run(orchestrator.ask("第 2 页讲什么", 1))
    user = (llm.messages or [{}])[-1].get("content", "")
    check("S4 指定页现取", "老师问的是第 2 页" in user
          and page_text(make_lesson(), 2) in user,
          "屏幕第 1 页、问第 2 页；prompt 含第 2 页原文")


def print_manual() -> None:
    print("\n人工 5 条（需要老师配合放映/翻页，脚本不伪造 PASS）：")
    print("  A4 老师打开 7.2.pptx → F5 → 翻到第 N 页；问“这一页讲什么”，看页码/依据是否对 N。")
    print("  A5 老师翻到第 2 页（纯图）；问“这页图讲什么”，答出图内信息或明说读不出，都算过。")
    print("  S2 老师在第 N 页提问 → 翻到 N+1 → 再问一句；下一问要用新页。")
    print("  S3 老师打开第二份跟页文件并切过去；页码要来自第二份。")
    print("  S5 老师打开图表页/视频页；图表能读图或明说，视频要明确说读不了视频内容。")


def main() -> int:
    auto_a1_drop()
    auto_a2_blank_desk()
    auto_a3_tag()
    auto_a6_mouth()
    auto_a7_no_budget()
    auto_a8_close()
    auto_s1_voice_fail()
    auto_s4_ask_page()
    ok = 0
    for name, passed, note in RESULTS:
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  ({note})" if note else ""))
        ok += int(passed)
    print(f"\n自动 8 条：{ok}/{len(RESULTS)} PASS")
    print_manual()
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
