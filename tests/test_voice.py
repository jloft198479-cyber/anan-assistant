from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from digital_human import commands
from digital_human.audio import AudioPlayer
from digital_human.config import Settings
from digital_human.lesson import LessonError
from digital_human.orchestrator import TONES
from digital_human.providers.base import TtsChunk
from digital_human.voice import PetVoice, resolve_question

# 收口的双条件：turn_end（这一轮的字都交给播放器了）+ audio_idle（播放器真的播空了），
# 两个都到才把状态切回 idle。少任一个都会重现「说完了嘴还在动」或「话说一半就被收口」。

CHUNK = np.full(480, 1000, dtype=np.int16).tobytes()


class _FakeStream:
    def start(self) -> None:
        pass

    def abort(self) -> None:
        pass

    def close(self) -> None:
        pass


def _no_hardware(self: AudioPlayer) -> None:
    if self._stream is None:
        self._stream = _FakeStream()


@pytest.fixture
def voice(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(AudioPlayer, "_ensure_stream_locked", _no_hardware)
    events: list[dict[str, Any]] = []
    pet = PetVoice(Settings(mock=True), events.append)
    try:
        yield pet, events
    finally:
        pet.close()


def _states(events: list[dict[str, Any]]) -> list[str]:
    return [str(event.get("state")) for event in events if event.get("type") == "state"]


def test_turn_end_closes_when_nothing_left_to_play(voice) -> None:
    pet, events = voice
    pet._on_turn_event({"type": "turn_end"})
    assert _states(events) == ["idle"]


def test_tone_is_forwarded_to_the_face_layer(voice) -> None:
    """语气事件以前到 voice 就断了；现在要送到桌宠，脸才有机会换。"""
    pet, events = voice
    pet._on_turn_event({"type": "tone", "tone": "鼓励"})
    assert {"type": "tone", "tone": "鼓励"} in events


def test_turn_error_stays_an_error_on_the_way_to_the_panel(voice) -> None:
    """轮内失败不能降级成条上一条提示——面板要靠它留红字 + 落盘。"""
    pet, events = voice
    pet._on_turn_event({"type": "turn_start", "turn_id": 7})
    pet._on_turn_event(
        {"type": "error", "turn_id": 7, "message": "这一轮没答上来"}
    )
    assert {"type": "error", "message": "这一轮没答上来"} in events
    assert not [e for e in events if e.get("type") == "notice"]


def test_a_turn_that_fails_midway_still_puts_the_pet_back_to_idle(voice) -> None:
    """断网这类中途失败不会有 turn_end：状态要当场收口，别卡在"正在说"（D4）。"""
    pet, events = voice
    pet._on_turn_event({"type": "turn_start", "turn_id": 8})

    pet._on_turn_event({"type": "error", "turn_id": 8, "message": "网络断了"})

    assert {"type": "error", "message": "网络断了"} in events
    assert _states(events) == ["idle"]


def test_failure_lets_the_already_queued_speech_play_out(voice) -> None:
    """手上还有没播完的声音：错误路径不许当场抢收尾，等播空了再落待机（D4）。"""
    pet, events = voice
    pet._on_turn_event({"type": "turn_start", "turn_id": 9})
    pet.player.is_idle = lambda: False          # type: ignore[method-assign]

    pet._on_turn_event({"type": "error", "turn_id": 9, "message": "网络断了"})
    assert _states(events) == []                # 话没播完，先不切待机

    pet._on_audio_event({"type": "audio_idle", "played_s": 1.5})

    assert _states(events) == ["idle"]
    # 半截话不能拿去校准语速，否则后面的字幕会越算越快
    assert next(e for e in events if e.get("type") == "spoken")["chars"] == 0


def test_a_stale_failure_does_not_close_the_new_turn(voice) -> None:
    """上一轮的迟到报错不能把新一轮的状态收回待机（错误路径不许抢正常流程）。"""
    pet, events = voice
    pet._on_turn_event({"type": "turn_start", "turn_id": 11})

    pet._on_turn_event({"type": "error", "turn_id": 10, "message": "上一轮的"})

    assert _states(events) == []
    assert not [e for e in events if e.get("type") == "error"]


def test_typed_question_skips_recognition_and_reaches_the_model(voice) -> None:
    """打字和按住说话走同一条路：同一份课件、同一个页码、照样出声。"""
    pet, events = voice

    class _RecordingOrch:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int | None]] = []

        async def ask(
            self, question: str, page: int | None, cancel_reason=None
        ) -> None:
            self.calls.append((question, page))

    orch = _RecordingOrch()
    pet._orchestrator = orch  # type: ignore[assignment]
    pet.ask_text("  这一页讲什么？ ", 7)
    pet._future.result(timeout=2)

    assert pet._turn_id == -1          # 新一轮还没收到 turn_start，旧声音先别接
    assert orch.calls == [("这一页讲什么？", 7)]
    assert {"type": "question", "text": "这一页讲什么？"} in events
    assert _states(events) == ["thinking", "idle"]


def test_old_turn_audio_is_dropped_until_the_new_turn_starts(voice) -> None:
    """打字问新问题时，上一轮还在路上的声音不能接着放。"""
    pet, _events = voice
    played: list[bytes] = []
    pet.player.enqueue = lambda pcm, chunk_id=None: played.append(pcm)  # type: ignore[method-assign]

    pet._on_turn_event({"type": "turn_start", "turn_id": 3})
    pet._on_turn_event({"type": "audio", "turn_id": 3, "pcm": CHUNK})
    pet._turn_id = -1                  # 新问题已经开头，新的 turn_start 还没到
    pet._on_turn_event({"type": "audio", "turn_id": 3, "pcm": CHUNK})

    assert played == [CHUNK]


def test_superseded_turn_does_not_reset_the_new_status(voice) -> None:
    """被新问题顶掉的旧一轮，结束时不许再发 idle。"""
    pet, events = voice

    class _Orch:
        async def ask(
            self, question: str, page: int | None, cancel_reason=None
        ) -> None:
            pass

    pet._ask_serial = 2
    asyncio.run(pet._ask(_Orch(), "旧问题", 1, 1))

    assert _states(events) == []


def test_typing_while_holding_the_mic_stops_the_recording(voice) -> None:
    """老师按着麦又改成打字：这一轮录音要收掉，别让麦克风一直开着。"""
    pet, _events = voice

    class _Recorder:
        stopped = 0

        def stop(self) -> bytes:
            self.stopped += 1
            return b""

        def close(self) -> None:
            pass

    class _Live:
        cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    class _Orch:
        async def ask(
            self, question: str, page: int | None, cancel_reason=None
        ) -> None:
            pass

    recorder, live = _Recorder(), _Live()
    pet.recorder = recorder  # type: ignore[assignment]
    pet._recording = True
    pet._live = live  # type: ignore[assignment]
    pet._orchestrator = _Orch()  # type: ignore[assignment]
    pet.ask_text("换个问题", None)
    pet._future.result(timeout=2)

    assert not pet._recording
    assert recorder.stopped == 1
    assert live.cancelled


def test_unclear_speech_offers_typing(voice) -> None:
    """识别服务断了不该只留一句“没听清”：顺手把打字窗打开。"""
    pet, events = voice

    async def _broken(_live):
        raise RuntimeError("识别服务断了")

    pet._listen = _broken  # type: ignore[method-assign]
    asyncio.run(pet._answer(object(), 2))

    assert any(event.get("type") == "ask" for event in events)
    assert any(event.get("message") == "没听清，再说一次或打字" for event in events)


def test_empty_recognition_also_offers_typing(voice) -> None:
    pet, events = voice

    async def _silent(_live):
        return "   "

    pet._listen = _silent  # type: ignore[method-assign]
    asyncio.run(pet._answer(object(), None))

    assert any(event.get("type") == "ask" for event in events)
    assert any(event.get("message") == "没听清，再说一次或打字" for event in events)


def test_turn_end_waits_while_audio_is_pending(voice) -> None:
    """还有声音没播完就收口，界面会写「第 N 页」而嘴还在动。"""
    pet, events = voice
    pet._on_turn_event({"type": "audio", "pcm": CHUNK})
    pet._on_turn_event({"type": "turn_end"})
    assert not pet.player.is_idle()
    assert "idle" not in _states(events)


def test_audio_idle_alone_does_not_close(voice) -> None:
    """播放器播空不等于这一轮说完了：模型可能还在吐下一句。"""
    pet, events = voice
    pet._on_audio_event({"type": "audio_idle"})
    assert "idle" not in _states(events)


def test_close_happens_only_after_both_conditions(voice) -> None:
    pet, events = voice
    pet._on_turn_event({"type": "audio", "pcm": CHUNK})
    pet._on_turn_event({"type": "turn_end"})
    assert _states(events) == []
    pet._on_audio_event({"type": "audio_idle"})
    assert _states(events) == ["idle"]


def test_audio_start_switches_to_speaking(voice) -> None:
    pet, events = voice
    pet._on_audio_event({"type": "audio_start"})
    assert _states(events) == ["speaking"]


def test_interrupt_returns_to_idle_at_once(voice) -> None:
    """老师再次按住说话时播放器发 audio_stop，状态必须立刻归位，不等 turn_end。"""
    pet, events = voice
    pet._on_turn_event({"type": "audio", "pcm": CHUNK})
    pet._on_turn_event({"type": "turn_end"})
    pet._on_audio_event({"type": "audio_stop"})
    assert _states(events) == ["idle"]


# ---------- 页码没读到：诚实说不知道，别假装在第 1 页 ----------

class _FakeLive:
    """松手后的识别会话：要什么给什么，不碰网。"""

    def __init__(self, text: str) -> None:
        self._text = text

    async def finish(self) -> str:
        return self._text

    def latest(self) -> str:
        return self._text


class _PageRecorder:
    def __init__(self) -> None:
        self.pages: list[int | None] = []

    async def ask(
            self, question: str, page: int | None, cancel_reason=None
        ) -> None:
        self.pages.append(page)


def test_page_none_reaches_the_prompt_instead_of_faking_page_1(voice) -> None:
    """页码没读到（WPS 怪癖、翻页动画的瞬间）要原样传 None。
    以前被抹成 1：模型被告知"在第 1 页"，答的就和屏幕对不上。"""
    pet, _events = voice
    recorder = _PageRecorder()
    pet._orchestrator = recorder  # type: ignore[assignment]
    asyncio.run(pet._answer(_FakeLive("这道题怎么做"), None))
    assert recorder.pages == [None]


def test_missing_voice_key_is_told_plainly_instead_of_did_not_hear(voice) -> None:
    """没填语音 Key 时要说清楚是缺 Key，不能被统一的"没听清"盖掉（D15）。"""
    from digital_human.providers.base import ProviderError

    pet, events = voice

    async def boom(_live):
        raise ProviderError("阿里云百炼还没填 Key：语音先关掉，用打字提问", kind="auth")

    pet._listen = boom  # type: ignore[method-assign]
    asyncio.run(pet._answer(_FakeLive("随便"), None))

    notices = [event["message"] for event in events if event.get("type") == "notice"]
    assert any("还没填 Key" in message for message in notices)
    assert "没听清，再说一次或打字" not in notices


# ---------- 命令回执这类现成话：直送合成，不占模型一轮 ----------

def test_speak_says_ready_made_words_in_the_remind_tone(voice) -> None:
    """「这份文件忘了，我重新读一遍」这类回执：走 [提醒] 档，沉一点、不像念通知。"""
    pet, _events = voice
    pet.speak("这份文件忘了，我重新读一遍")

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pet._tts.last_open is None:
        time.sleep(0.01)
    expect_rate, expect_pitch = TONES["提醒"]
    rate = round(expect_rate * pet.settings.speech_rate, 2)
    assert pet._tts.last_open == (rate, expect_pitch)


def test_speak_stays_quiet_while_an_answer_is_playing(voice) -> None:
    """回答还没播完又要出声：两条声音挤进同一个播放器会叠成杂音，宁可不念。"""
    pet, _events = voice
    pet._on_turn_event({"type": "audio", "pcm": CHUNK})
    pet.speak("这份文件忘了，我重新读一遍")
    time.sleep(0.2)
    assert pet._tts.last_open is None


class _SlowSayTask:
    """命令回执用的假合成：一直慢慢吐声，方便看按麦能不能把它停掉。"""

    def __init__(self, owner: _SlowSayTts) -> None:
        self.owner = owner

    async def push(self, text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def audio(self):
        while True:
            await asyncio.sleep(0.02)
            yield TtsChunk(pcm=CHUNK)

    async def close(self) -> None:
        self.owner.closed = True


class _SlowSayTts:
    def __init__(self) -> None:
        self.closed = False

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> _SlowSayTask:
        return _SlowSayTask(self)


def test_pressing_mic_stops_a_command_receipt(voice, monkeypatch) -> None:
    """命令回执念到一半按麦：回执任务要当场停掉，不能继续往播放器塞声（D14）。"""
    pet, _events = voice
    tts = _SlowSayTts()
    pet._tts = tts  # type: ignore[assignment]
    enqueued: list[bytes] = []
    pet.player.enqueue = enqueued.append  # type: ignore[method-assign]
    pet._gate = lambda: None
    monkeypatch.setattr(pet.recorder, "start", lambda: (False, "没麦克风"))

    pet.speak("这份文件忘了，我重新读一遍")
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and not enqueued:
        time.sleep(0.01)
    assert enqueued

    pet.press()
    count = len(enqueued)
    time.sleep(0.15)

    assert tts.closed is True
    assert len(enqueued) == count            # 停掉之后一个音都不许再进来


# ---------- 换课件：读得慢也不能丢，更不能拿旧课件答 ----------

def test_switching_deck_while_loading_is_not_dropped(voice, monkeypatch, tmp_path) -> None:
    """第一份还在解析时老师又换了课件，第二次请求不能被静默丢掉。"""
    import threading
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, _events = voice
    first, second = str(tmp_path / "一.pptx"), str(tmp_path / "二.pptx")
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def fake_load(path, main_file=None, on_status=None, settings=None):
        calls.append(str(path))
        index = len(calls)
        if index == 1:
            started.set()
            release.wait(5)
        return SimpleNamespace(
            lesson_id=f"fake-{index}",
            root="",
            page_count=index,
            title=f"第{index}份",
            slides=[],
            chunks=[],
            sources=[],
            warnings=[],
        )

    monkeypatch.setattr(voice_module, "load_lesson", fake_load)
    pet.attach_lesson_file(first)
    assert started.wait(5), "第一份课件没有开始解析"

    pet.attach_lesson_file(second)
    release.set()

    deadline = time.time() + 5
    while time.time() < deadline and pet._loaded != second:
        time.sleep(0.02)
    assert calls == [first, second]
    assert pet._loaded == second
    assert pet._lesson.title == "第2份"


def test_same_path_same_content_leaves_the_ready_object_alone(voice, tmp_path) -> None:
    """同一路径、文件没变：第二次挂载直接跳过，问答对象原样活着。"""
    pet, _events = voice
    deck = tmp_path / "这一课.md"
    deck.write_text("# 标题\n\n正文内容。", encoding="utf-8")

    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: pet._orchestrator is not None and not pet._loading)
    ready = pet._orchestrator
    lesson = pet._lesson

    pet.attach_lesson_file(str(deck))
    time.sleep(0.2)

    assert pet._orchestrator is ready
    assert pet._lesson is lesson
    assert not pet._loading


def test_same_path_new_content_reloads_and_keeps_the_old_object_until_done(
    voice, tmp_path
) -> None:
    """同路径内容变了：必须重读；重读期间旧问答还在，建好再换，不出现空档。"""
    pet, _events = voice
    deck = tmp_path / "这一课.md"
    deck.write_text("# 标题\n\n短正文。", encoding="utf-8")

    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: pet._orchestrator is not None and not pet._loading)
    old_orchestrator = pet._orchestrator
    old_id = pet._lesson.lesson_id
    old_size = deck.stat().st_size

    deck.write_text("# 标题\n\n" + "更长的正文。" * 200, encoding="utf-8")
    assert deck.stat().st_size != old_size

    pet.attach_lesson_file(str(deck))
    assert pet._orchestrator is old_orchestrator      # 换之前不许清空
    _wait_for(
        lambda: not pet._loading
        and pet._orchestrator is not None
        and pet._lesson.lesson_id != old_id
    )

    assert pet._orchestrator is not None
    assert pet._lesson.lesson_id != old_id


def test_forget_then_attach_rebuilds_without_clearing_early(voice, tmp_path) -> None:
    """`/重来`：先让版本键失效，再走同一条挂载；旧问答留到新对象建好。"""
    pet, _events = voice
    deck = tmp_path / "这一课.md"
    deck.write_text("# 标题\n\n正文内容。", encoding="utf-8")

    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: pet._orchestrator is not None and not pet._loading)
    old_orchestrator = pet._orchestrator

    pet.invalidate_loaded()
    pet.attach_lesson_file(str(deck))
    assert pet._orchestrator is old_orchestrator      # 旧对象先顶着
    _wait_for(lambda: not pet._loading and pet._orchestrator is not None
              and pet._orchestrator is not old_orchestrator)

    assert pet._orchestrator is not None
    assert not pet._loading


def test_a_new_prep_note_reloads_even_when_the_deck_file_is_unchanged(
    voice, tmp_path
) -> None:
    """课件没动、但重新备过课（笔记 `created` 变了）：必须重新挂载吃新笔记。

    笔记只活在 `Session` 里（这里用一只 dict 顶替它），不落盘——版本键里带着
    `created`，所以"文件没变但备过一遍"这条路依然成立。
    """
    pet, _events = voice
    deck = tmp_path / "这一课.md"
    deck.write_text("# 标题\n\n正文内容。", encoding="utf-8")
    notes: dict[str, Any] = {}
    pet._note_for = lambda path: notes.get(str(path))

    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: pet._orchestrator is not None and not pet._loading)
    old_orchestrator = pet._orchestrator
    assert pet._orchestrator.page_notes == {}

    notes[str(deck)] = _fake_note(str(deck), tmp_path,
                                  page="这是重新备过的新笔记", created=time.time() + 1)

    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: not pet._loading and pet._orchestrator is not None
              and pet._orchestrator.page_notes == {1: "这是重新备过的新笔记"})

    assert pet._orchestrator is not old_orchestrator
    assert pet._orchestrator.page_notes == {1: "这是重新备过的新笔记"}


def test_failed_switch_falls_back_to_general_qa(voice, monkeypatch, tmp_path) -> None:
    """换一份读不进来：要退回通用问答，不能把按麦永远卡在“还在准备”。"""
    import digital_human.voice as voice_module

    pet, events = voice
    deck = tmp_path / "坏课件.md"
    deck.write_text("# 坏\n\n内容", encoding="utf-8")
    old_orchestrator = pet._orchestrator

    def broken(*_args, **_kwargs):
        raise LessonError("这份课件打不开")

    monkeypatch.setattr(voice_module, "load_lesson", broken)
    pet.attach_lesson_file(str(deck))
    _wait_for(lambda: not pet._loading)

    assert pet._orchestrator is not None
    assert pet._orchestrator is not old_orchestrator
    assert any("打不开" in str(event.get("message")) for event in events)


def test_deck_reader_gets_the_running_settings(voice, monkeypatch, tmp_path) -> None:
    """读课件时必须把正在跑的设置递下去：看图开关、五类模型位都在里面。

    以前这里没传 settings，load_lesson 落回出厂默认（没 Key、不开图），
    老师勾了「识别课件图片」也永远不生效。
    """
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, _events = voice
    seen: list[object] = []

    def fake_load(path, main_file=None, on_status=None, settings=None):
        seen.append(settings)
        return SimpleNamespace(
            lesson_id="fake", root="", page_count=1, title="一份",
            slides=[], chunks=[], sources=[], warnings=[],
        )

    monkeypatch.setattr(pet, "_note_for", lambda _path: None)
    monkeypatch.setattr(voice_module, "load_lesson", fake_load)
    pet.attach_lesson_file(str(tmp_path / "一.pptx"))
    _wait_for(lambda: seen)
    assert seen[0] is pet.settings


def test_old_deck_is_not_used_while_the_next_one_loads(voice, monkeypatch, tmp_path) -> None:
    """切换期间新课件的文字还没读进来，不能拿上一份课件答问题。"""
    import threading
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, events = voice
    first, second = str(tmp_path / "一.pptx"), str(tmp_path / "二.pptx")
    gate = threading.Event()
    calls: list[str] = []

    def fake_load(path, main_file=None, on_status=None, settings=None):
        calls.append(str(path))
        if len(calls) == 1:
            return SimpleNamespace(
                lesson_id="fake-first", page_count=1, title="第一份",
                root="",
                slides=[], chunks=[], sources=[], warnings=[]
            )
        gate.wait(5)
        return SimpleNamespace(
            lesson_id="fake-second", page_count=2, title="第二份",
            root="",
            slides=[], chunks=[], sources=[], warnings=[]
        )

    monkeypatch.setattr(voice_module, "load_lesson", fake_load)
    pet.attach_lesson_file(first)
    deadline = time.time() + 5
    while time.time() < deadline and pet._lesson is None:
        time.sleep(0.02)
    assert pet._lesson is not None

    pet.attach_lesson_file(second)
    try:
        # 第二份的解析线程起来之后，旧课件必须已经撤掉
        deadline = time.time() + 5
        while time.time() < deadline and len(calls) < 2:
            time.sleep(0.02)
        assert calls[-1] == second
        assert pet._lesson is None
        pet.press()
        assert any("还在读" in str(event.get("message", "")) for event in events)
    finally:
        gate.set()


# ---------- 松手到开口：能不等就不等 ----------

class FakeLive:
    """只提供 resolve_question 需要的两个动作。"""

    def __init__(self, partial: str, final: str, delay: float) -> None:
        self._partial = partial
        self._final = final
        self._delay = delay

    def latest(self) -> str:
        return self._partial

    async def finish(self) -> str:
        await asyncio.sleep(self._delay)
        return self._final


def test_final_wins_when_it_arrives_within_grace() -> None:
    async def case() -> str:
        return await resolve_question(FakeLive("中间结果", "最终结果", 0.0), grace_s=0.2)

    assert asyncio.run(case()) == "最终结果"


def test_partial_starts_the_turn_when_final_is_slow() -> None:
    """实测松手那一刻中间结果已是完整一句话，不该为等标点再干耗半秒。"""

    async def case() -> tuple[str, float]:
        started = time.perf_counter()
        text = await resolve_question(
            FakeLive("这一页的主要内容是什么", "这一页的主要内容是什么？", 1.0), grace_s=0.05
        )
        return text, time.perf_counter() - started

    text, cost = asyncio.run(case())
    assert text == "这一页的主要内容是什么"
    assert cost < 0.3  # 没有等那 1 秒


def test_short_partial_still_waits_for_the_real_thing() -> None:
    """"这"两个字都不到，拿去问模型只会答非所问，宁可多等。"""

    async def case() -> str:
        return await resolve_question(FakeLive("这", "这一页讲什么", 0.3), grace_s=0.05)

    assert asyncio.run(case()) == "这一页讲什么"


# ---------- 备课：笔记跟着当前页走 ----------


def _notices(events: list[dict[str, Any]]) -> list[str]:
    return [str(event.get("message")) for event in events if event.get("type") == "notice"]


def _wait_for(condition, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.02)


def _fake_note(deck: str, tmp: Any, *, page: str = "学生常把极限和函数值混为一谈",
               created: float = 0) -> Any:
    from digital_human.prep import PrepNote

    return PrepNote(
        folder=str(tmp),
        title="函数的极限",
        main_file=deck,
        page_count=3,
        supplement_count=1,
        pages={1: page},
        sources=[],
        created=created,
    )


def test_attaching_a_prepared_deck_carries_its_page_notes(voice, monkeypatch, tmp_path) -> None:
    """上课放的正是备过的那一份：笔记必须立刻挂上，卡片也要说已备好。"""
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, events = voice
    deck = str(tmp_path / "函数的极限.pptx")
    note = _fake_note(deck, tmp_path)
    monkeypatch.setattr(pet, "_note_for", lambda _path: note)
    monkeypatch.setattr(
        voice_module,
        "load_lesson",
        lambda _path, main_file=None, on_status=None, settings=None,
               files=None, allow_main=True: SimpleNamespace(
            lesson_id="fake-prepared",
            root="",
            page_count=3,
            title="函数的极限",
            slides=[],
            chunks=[],
            sources=[],
            warnings=[],
        ),
    )

    pet.attach_lesson_file(deck)
    _wait_for(lambda: pet._orchestrator is not None and _notices(events))
    assert pet._orchestrator.page_notes == {1: "学生常把极限和函数值混为一谈"}
    messages = _notices(events)
    assert any("已备好" in message and "函数的极限" in message for message in messages)


def test_a_no_deck_note_does_not_block_the_deck_on_screen(
    voice, monkeypatch, tmp_path
) -> None:
    """这一课以前只拖过资料（笔记里没有课本）：现在 PowerPoint 放起一份课件，
    页码照样要跟屏幕走——旧笔记的「没有课本」只管读文件夹，不管老师正在放的那份。"""
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, _events = voice
    deck = str(tmp_path / "函数的极限.pptx")
    note = _fake_note(deck, tmp_path)
    note.main_file = ""                       # 旧笔记：这一课当时没有课本
    monkeypatch.setattr(pet, "_note_for", lambda _path: note)
    calls: list[dict] = []

    def fake(_path, **kw):
        calls.append(kw)
        return SimpleNamespace(
            lesson_id="fake", root="", page_count=3, title="函数的极限",
            slides=[], chunks=[], sources=[], warnings=[],
        )

    monkeypatch.setattr(voice_module, "load_lesson", fake)
    pet.attach_lesson_file(deck)
    _wait_for(lambda: bool(calls))

    assert calls[0]["main_file"] == deck
    assert calls[0]["allow_main"] is True


def test_attaching_a_no_deck_folder_never_picks_a_deck_by_itself(
    voice, monkeypatch, tmp_path
) -> None:
    """只挂文件夹（这一课没有课本）：明确告诉读盘那边别自动挑一份，
    否则老师刚从清单里删掉的课件，一问一答又自己长回来了。"""
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, _events = voice
    note = _fake_note("", tmp_path)
    note.main_file = ""
    monkeypatch.setattr(pet, "_note_for", lambda _path: note)
    calls: list[dict] = []

    def fake(_path, **kw):
        calls.append(kw)
        return SimpleNamespace(
            lesson_id="fake", root="", page_count=0, title="这一课",
            slides=[], chunks=[], sources=[], warnings=[],
        )

    monkeypatch.setattr(voice_module, "load_lesson", fake)
    pet.attach_lesson_folder(str(tmp_path))
    _wait_for(lambda: bool(calls))

    assert calls[0]["main_file"] is None
    assert calls[0]["allow_main"] is False


def test_unprepared_deck_says_so_instead_of_answering_from_elsewhere(
    voice, monkeypatch, tmp_path
) -> None:
    """没备课就直说：老师才知道该去点「备课」，而不是以为它读过资料。"""
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    pet, events = voice
    monkeypatch.setattr(pet, "_note_for", lambda _path: None)
    monkeypatch.setattr(
        voice_module,
        "load_lesson",
        lambda _path, main_file=None, on_status=None, settings=None: SimpleNamespace(
            lesson_id="fake-unprepared",
            root="",
            page_count=8,
            title="函数的极限",
            slides=[],
            chunks=[],
            sources=[],
            warnings=[],
        ),
    )

    pet.attach_lesson_file(str(tmp_path / "函数的极限.pptx"))
    _wait_for(lambda: pet._orchestrator is not None and _notices(events))
    assert pet._orchestrator.page_notes == {}
    messages = _notices(events)
    assert any("没备课" in message and "8 页" in message for message in messages)


def test_prepare_failure_is_reported_and_the_pet_keeps_working(voice, monkeypatch, tmp_path) -> None:
    """扫描版 PDF 读不到字：说清楚原因，别让老师对着小人猜。"""
    import digital_human.voice as voice_module
    from digital_human.prep import PrepError

    pet, events = voice

    def boom(_path, *, progress=None, files=None, cancelled=None, settings=None,
             no_deck=False, summarize=None):
        raise PrepError("资料里没找到能读的文字")

    monkeypatch.setattr(voice_module.prep, "prepare", boom)
    pet._preparing = True
    pet._prepare_loop(str(tmp_path))
    results = [event for event in events if event.get("type") == "prep"]
    assert results and results[-1]["ok"] is False
    assert "没找到能读的文字" in str(results[-1]["message"])
    assert pet._preparing is False


def test_prepare_hands_the_main_file_to_the_pet(voice, monkeypatch, tmp_path) -> None:
    """备课完成只报“主讲件是谁”，挂不挂由桌宠按“有没有人在放映”决定。"""
    import digital_human.voice as voice_module

    pet, events = voice
    deck = str(tmp_path / "函数的极限.pptx")
    note = _fake_note(deck, tmp_path)
    monkeypatch.setattr(
        voice_module.prep, "prepare",
        lambda _path, progress=None, files=None, cancelled=None, settings=None,
               no_deck=False, summarize=None: note,
    )
    pet._preparing = True
    pet._prepare_loop(str(tmp_path))
    results = [event for event in events if event.get("type") == "prep"]
    assert results and results[-1]["ok"] is True
    assert "函数的极限" in str(results[-1]["message"])
    assert any(event.get("type") == "prepared" and event.get("main") == deck for event in events)
    assert pet._load_target is None  # voice 不再自己决定挂哪份


# ---------- 参考书：勾过的书跟着这一课进上下文 ----------


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path):
    from digital_human import config

    config.data_dir.cache_clear()
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path / "data"))
    yield tmp_path / "data"
    config.data_dir.cache_clear()


def _attach_fake(pet, monkeypatch, lesson_id: str, deck: str) -> None:
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    monkeypatch.setattr(pet, "_note_for", lambda _path: None)
    monkeypatch.setattr(
        voice_module,
        "load_lesson",
        lambda _path, main_file=None, on_status=None, settings=None: SimpleNamespace(
            lesson_id=lesson_id,
            root="",
            page_count=2,
            title="函数的极限",
            slides=[],
            chunks=[],
            sources=[],
            warnings=[],
        ),
    )
    pet.attach_lesson_file(deck)


# ---------- 关课件 / 重复按键：两条把老师卡在课上的坑 ----------


def test_detach_lesson_falls_back_to_general_mode(voice) -> None:
    """PPT 关掉后必须换回通用模式：否则按麦永远只回"还在准备"，半节课哑掉。"""
    pet, events = voice
    pet.detach_lesson()
    assert pet.lesson is None
    assert pet._orchestrator is not None

    pet.press()
    assert not any("还在准备" in str(event.get("message", "")) for event in events)
    assert "listening" in _states(events)
    pet.release(None)


def test_second_press_while_recording_is_ignored(voice) -> None:
    """菜单抢走松手信号后，老师再按一次麦不能把上一段录音扔掉重来。"""
    pet, events = voice
    pet.press()
    pet.press()
    assert _states(events).count("listening") == 1
    pet.release(None)


def test_cancel_lets_go_of_the_mic_without_asking(voice) -> None:
    """菜单弹出来时把这半句扔掉：不能提交，也不能让麦克风一直开着。"""
    pet, events = voice
    pet.press()
    pet.cancel()
    assert pet._recording is False
    assert pet._live is None
    assert "thinking" not in _states(events)
    assert _states(events)[-1] == "idle"


def test_cancel_without_recording_does_nothing(voice) -> None:
    """没在录音时收麦是空动作：别平白多刷一条"回到空闲"。"""
    pet, events = voice
    before = list(events)
    pet.cancel()
    assert events == before


# ---------- 取消原因：按麦打断要带原因，不能和“重来”共用一个出口 ----------


def test_pressing_the_mic_marks_the_running_turn_as_an_interrupt(voice) -> None:
    """拆掉 press 里写原因那一行，这一轮就会被当成“重来”：半截话不写历史，接不上。"""
    pet, _events = voice
    held: dict[str, Any] = {}

    class _Blocking:
        async def ask(self, question: str, page: int | None, cancel_reason=None) -> None:
            held["reason"] = cancel_reason
            await asyncio.sleep(10)

    pet._orchestrator = _Blocking()  # type: ignore[assignment]
    pet.ask_text("讲讲第一章", 1)
    for _ in range(400):
        if "reason" in held:
            break
        time.sleep(0.005)
    assert held["reason"] is not None, "ask 没拿到取消原因的回调，接线断了"

    pet.press()

    assert held["reason"]() == "interrupt"  # type: ignore[operator]
    pet.cancel()


def test_forget_marks_the_running_turn_as_forget(voice) -> None:
    """“重来”必须带自己的原因：否则那半截会被当成被打断，跟着旧记录赖进新的一课。"""
    pet, events = voice
    held: dict[str, Any] = {}

    class _Blocking:
        async def ask(self, question: str, page: int | None, cancel_reason=None) -> None:
            held["reason"] = cancel_reason
            await asyncio.sleep(10)

    pet._orchestrator = _Blocking()  # type: ignore[assignment]
    pet.ask_text("讲讲第一章", 1)
    for _ in range(400):
        if "reason" in held:
            break
        time.sleep(0.005)

    pet._run_command("forget")

    assert held["reason"]() == "forget"  # type: ignore[operator]
    assert {"type": "command", "name": "forget"} in events


# ---------- 命令：本地判掉，不发模型、不进课堂记录 ----------


class _AskRecorder:
    """只记"有没有被问"，不真跑模型。"""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def ask(
            self, question: str, page: int | None, cancel_reason=None
        ) -> None:
        self.asked.append(question)


def test_typed_command_never_reaches_the_model(voice) -> None:
    """打 `/重来` 不能被当成问题：模型会认真解释"重来的意义"。"""
    pet, events = voice
    recorder = _AskRecorder()
    pet._orchestrator = recorder  # type: ignore[assignment]

    pet.ask_text("/重来", 3)

    assert recorder.asked == []
    assert not any(event.get("type") == "question" for event in events)
    assert {"type": "command", "name": "forget"} in events


def test_spoken_command_is_caught_after_recognition(voice) -> None:
    """说话这条路的判定在识别之后——只写打字那一处，就会出现"打字能用、说话不能用"。

    `/重来` 只认打字：嘴上说出"重来"必须**当场挡下**，既不能漏进模型去答题，
    也不能什么都不发生（老师得知道为什么说不动）。
    """
    pet, events = voice
    recorder = _AskRecorder()
    pet._orchestrator = recorder  # type: ignore[assignment]

    asyncio.run(pet._answer(_FakeLive("重来。"), 5))

    assert recorder.asked == []
    assert {"type": "command", "name": commands.TYPED_ONLY} in events


def test_command_takes_back_the_thinking_status(voice) -> None:
    """松手那一刻界面就显示"正在想"了；命令判完必须收回 idle。

    不收回的话桌宠一直挂着"正在想…"，老师会以为它卡死了。
    """
    pet, events = voice

    pet._run_command(commands.TYPED_ONLY)

    assert _states(events) == ["idle"]
    assert {"type": "command", "name": commands.TYPED_ONLY} in events


def test_command_cancels_the_turn_in_flight(voice) -> None:
    """命令是新动作，不是接着上一句：在飞的那一轮要作废。

    不作废的话它答完还会往课堂记录里补一行——`/重来` 刚清干净又被写回来。
    """
    pet, _events = voice
    before = pet._ask_serial

    pet._run_command("forget")

    assert pet._ask_serial == before + 1


def test_spoken_quit_is_refused_at_the_voice_layer(voice) -> None:
    """退出不可逆：语音说"退出"只回一句提示，不发模型。"""
    pet, events = voice
    recorder = _AskRecorder()
    pet._orchestrator = recorder  # type: ignore[assignment]

    asyncio.run(pet._answer(_FakeLive("退出"), None))

    assert recorder.asked == []
    assert {"type": "command", "name": commands.TYPED_ONLY} in events


# ---------- 同一份文件的第二个入口：复用那次装载 ----------


def test_reuses_the_load_that_is_already_running(voice, tmp_path) -> None:
    """拖入后在读同一份：再来的"打开文件事件"复用这趟，不另起一次。"""
    pet, _events = voice
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    pet._loading = True
    pet._load_target = str(deck)
    pet._reload = False

    assert pet.reuses(str(deck))
    assert not pet.reuses(str(tmp_path / "另一份.pptx"))


def test_reuses_the_file_already_loaded_when_it_has_not_changed(voice, tmp_path) -> None:
    """已经读好、文件没变：直接认，不再读一遍。"""
    pet, _events = voice
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    pet._loading = False
    pet._loaded = str(deck)
    pet._loaded_stamp = pet._stamp(str(deck))

    assert pet.reuses(str(deck))

    deck.write_bytes(b"xx")          # 文件变了：要重读，不算复用
    assert not pet.reuses(str(deck))


# ---------- 大文件「每章一句话」的接线（D23/G3） ----------


def test_mock_lessons_never_summarize(voice, monkeypatch, tmp_path) -> None:
    """mock 的假服务商不参与摘章：它的话是假的，写进地图会骗老师。"""
    import digital_human.voice as voice_module

    pet, _events = voice
    captured: dict = {}
    note = _fake_note(str(tmp_path / "函数的极限.pptx"), tmp_path)

    def spy(_path, *, progress=None, files=None, cancelled=None, settings=None,
            no_deck=False, summarize=None):
        captured["summarize"] = summarize
        return note

    monkeypatch.setattr(voice_module.prep, "prepare", spy)
    # Settings 是冻结的：换整份，别改字段
    monkeypatch.setattr(pet, "settings", replace(pet.settings, mock=True))
    pet._preparing = True
    pet._prepare_loop(str(tmp_path))
    assert captured["summarize"] is None

    monkeypatch.setattr(pet, "settings", replace(pet.settings, mock=False))
    pet._prepare_loop(str(tmp_path))
    assert captured["summarize"] == pet._summarize_chapters


def test_summarize_chapters_bridges_the_llm_lines_by_line() -> None:
    """钩子把章清单交给模型、把回答按行带回来；阻塞在备课线程、模型在主 loop。"""
    import asyncio
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    class _Llm:
        async def stream(self, messages, *, max_tokens=300):
            assert "章节清单" in messages[0]["content"]
            assert "力学" in messages[0]["content"]
            yield "力学讲力。\n"
            yield "热学讲热。\n"

    async def main():
        pet = SimpleNamespace(_llm=_Llm(), _loop=asyncio.get_running_loop())
        return await asyncio.to_thread(
            voice_module.PetVoice._summarize_chapters, pet, "物理.md",
            [("力学", "力是相互作用"), ("热学", "热是分子运动")],
        )

    assert asyncio.run(main()) == ["力学讲力。", "热学讲热。"]


def test_summarize_chapters_degrades_to_none_when_the_model_fails(monkeypatch) -> None:
    """模型挂了返回 None（地图退回目录＋开头），不许把异常抛进备课线程。"""
    import asyncio
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    class _Broken:
        async def stream(self, messages, *, max_tokens=300):
            raise RuntimeError("服务挂了")
            yield ""  # pragma: no cover — 让它成为 async generator

    async def main():
        pet = SimpleNamespace(_llm=_Broken(), _loop=asyncio.get_running_loop())
        return await asyncio.to_thread(
            voice_module.PetVoice._summarize_chapters, pet, "物理.md",
            [("力学", "力是相互作用")],
        )

    assert asyncio.run(main()) is None


def test_summarize_chapters_times_out_instead_of_hanging_the_prep(monkeypatch) -> None:
    """超时收场：地图退回目录＋开头，备课继续（D24：不许卡住整批）。"""
    import asyncio
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    monkeypatch.setattr(voice_module, "SUMMARY_TIMEOUT_S", 0.2)

    class _Slow:
        async def stream(self, messages, *, max_tokens=300):
            await asyncio.sleep(5)
            yield ""  # pragma: no cover

    async def main():
        pet = SimpleNamespace(_llm=_Slow(), _loop=asyncio.get_running_loop())
        return await asyncio.to_thread(
            voice_module.PetVoice._summarize_chapters, pet, "物理.md",
            [("力学", "力是相互作用")],
        )

    assert asyncio.run(main()) is None


def test_summarize_chapters_stops_promptly_when_prep_is_cancelled(monkeypatch) -> None:
    """备课点了取消：不等摘要模型超时，半秒内就收手（D18）。"""
    import asyncio
    import threading
    from types import SimpleNamespace

    import digital_human.voice as voice_module

    monkeypatch.setattr(voice_module, "SUMMARY_TIMEOUT_S", 2.0)

    class _Slow:
        async def stream(self, messages, *, max_tokens=300):
            await asyncio.sleep(5)
            yield ""  # pragma: no cover

    async def main():
        cancel = threading.Event()
        pet = SimpleNamespace(
            _llm=_Slow(), _loop=asyncio.get_running_loop(), _prep_cancel=cancel
        )
        timer = threading.Timer(0.05, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            result = await asyncio.to_thread(
                voice_module.PetVoice._summarize_chapters, pet, "物理.md",
                [("力学", "力是相互作用"), ("热学", "热是分子运动")],
            )
        finally:
            timer.cancel()
        return result, time.monotonic() - started

    result, elapsed = asyncio.run(main())
    assert result is None
    assert elapsed < 0.8
