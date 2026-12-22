from __future__ import annotations

import asyncio
import threading
from concurrent.futures import CancelledError

import pytest

from digital_human.live_asr import LiveAsr


class FakeSession:
    def __init__(self, log: list[bytes]) -> None:
        self._log = log

    async def push(self, pcm: bytes) -> None:
        self._log.append(pcm)

    async def finish(self) -> str:
        self._log.append(b"<fin>")
        return "极限是什么"

    async def close(self) -> None:
        self._log.append(b"<close>")


class FakeAsr:
    def __init__(self) -> None:
        self.log: list[bytes] = []
        self.opened = 0

    async def open(self, sample_rate: int) -> FakeSession:
        self.opened += 1
        self.log.append(f"<open {sample_rate}>".encode())
        return FakeSession(self.log)


@pytest.fixture
def loop():
    """真的起一个事件循环线程——LiveAsr 的价值就在于跨线程，用假循环测不出东西。"""
    event_loop = asyncio.new_event_loop()
    thread = threading.Thread(target=event_loop.run_forever, name="test-loop", daemon=True)
    thread.start()
    try:
        yield event_loop
    finally:
        event_loop.call_soon_threadsafe(event_loop.stop)
        thread.join(timeout=2)


def _finish(live: LiveAsr, loop) -> str:
    return asyncio.run_coroutine_threadsafe(live.finish(), loop).result(timeout=3)


def test_frames_go_up_in_order_and_finish_waits_for_all_of_them(loop) -> None:
    """松手那一刻队列里还剩几块，必须先推完再收尾，否则最后一两个字会丢。"""
    asr = FakeAsr()
    live = LiveAsr(asr, 16000, loop)  # type: ignore[arg-type]
    live.start()
    for chunk in (b"a", b"b", b"c"):
        live.feed(chunk)

    assert _finish(live, loop) == "极限是什么"
    assert asr.log == [b"<open 16000>", b"a", b"b", b"c", b"<fin>", b"<close>"]


def test_frames_arriving_before_start_are_kept(loop) -> None:
    """开麦那一瞬间回调就开始了，比 start() 早几十毫秒也一块不能丢。"""
    asr = FakeAsr()
    live = LiveAsr(asr, 16000, loop)  # type: ignore[arg-type]
    live.feed(b"first")
    live.start()
    live.feed(b"second")

    _finish(live, loop)
    assert asr.log[1:3] == [b"first", b"second"]


def test_empty_frames_are_ignored(loop) -> None:
    asr = FakeAsr()
    live = LiveAsr(asr, 16000, loop)  # type: ignore[arg-type]
    live.start()
    live.feed(b"")

    _finish(live, loop)
    assert b"" not in asr.log


def test_cancel_stops_the_turn_without_finishing(loop) -> None:
    """按下太短被作废时，绝不能还去要一份识别结果。"""
    asr = FakeAsr()
    live = LiveAsr(asr, 16000, loop)  # type: ignore[arg-type]
    live.start()
    live.feed(b"a")
    live.cancel()

    with pytest.raises(CancelledError):
        _finish(live, loop)
    assert b"<fin>" not in asr.log
    assert b"<close>" in asr.log  # 会话仍然被关掉，不漏连接
