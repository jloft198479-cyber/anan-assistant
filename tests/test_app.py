from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator

from digital_human.app import App
from digital_human.config import Settings
from digital_human.lesson import ChunkRecord, Lesson, SlideRecord


class FakeSession:
    def __init__(self, question: str) -> None:
        self.question = question
        self.pushed = bytearray()
        self.closed = False

    async def push(self, pcm: bytes) -> None:
        self.pushed.extend(pcm)

    async def finish(self) -> str:
        return self.question

    async def close(self) -> None:
        self.closed = True


class FakeAsr:
    def __init__(self, question: str) -> None:
        self.session = FakeSession(question)

    async def open(self, sample_rate: int) -> FakeSession:
        del sample_rate
        return self.session


class FakeLlm:
    async def _stream(self, messages) -> AsyncIterator[str]:
        del messages
        for piece in ("先说结论。", "再补充一句。"):
            yield piece

    def stream(self, messages, *, max_tokens: int = 300):
        del max_tokens
        return self._stream(messages)


class SilentTask:
    async def push(self, text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def audio(self):
        if False:
            yield None

    async def close(self) -> None:
        return None


class SilentTts:
    def open(self) -> SilentTask:
        return SilentTask()


def make_lesson() -> Lesson:
    return Lesson(
        lesson_id="test",
        title="极限",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="极限", text="极限的直观定义。")],
        chunks=[
            ChunkRecord(
                id=1,
                page=1,
                source="主课件第 1 张",
                text="极限的直观定义。",
                heading="极限",
            )
        ],
        sources=[],
    )


def test_stream_listen_uploads_before_release_and_starts_turn() -> None:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    app = App(make_lesson(), Settings(mock=True), loop)
    asr = FakeAsr("极限是什么？")
    app.orchestrator.asr = asr
    app.orchestrator.llm = FakeLlm()
    app.orchestrator.tts = SilentTts()
    events: list[dict] = []
    app.orchestrator.emit = events.append

    try:
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        task = asyncio.run_coroutine_threadsafe(app._stream_listen(queue), loop)
        pcm = b"\x01\x00" * 1600
        loop.call_soon_threadsafe(queue.put_nowait, pcm)
        loop.call_soon_threadsafe(queue.put_nowait, None)

        deadline = time.time() + 5
        while time.time() < deadline and not any(e["type"] == "turn_end" for e in events):
            time.sleep(0.02)
        task.result(timeout=2)
    finally:
        app.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()

    assert bytes(asr.session.pushed) == pcm
    assert asr.session.closed
    assert events[0]["type"] == "turn_start"
    assert events[0]["question"] == "极限是什么？"
    assert any(event["type"] == "turn_end" for event in events)
