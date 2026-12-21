from __future__ import annotations

import asyncio
import math
import re
from collections.abc import AsyncIterator

import numpy as np

from .base import AsrSession, TtsChunk, TtsTask, WordTiming

_DEFAULT_ANSWER = (
    "这一页主要讲极限的直观含义。"
    "当自变量无限接近某个值时，函数值也会稳定地接近一个确定的数，这个数就是极限。"
    "看图的时候先看横轴靠近的点，再看纵轴对应的值。"
)
_DEFAULT_QUESTION = "这一页的主要内容是什么？"


class MockAsrSession:
    def __init__(self, question: str) -> None:
        self.question = question
        self.pcm = bytearray()

    @property
    def partial(self) -> str:
        # 测试替身没有真正的流式识别，按已收到的音频比例"假装"逐字出结果
        if not self.pcm:
            return ""
        return self.question[: max(1, int(len(self.question) * min(1.0, len(self.pcm) / 32000)))]

    async def push(self, pcm: bytes) -> None:
        self.pcm.extend(pcm)

    async def finish(self) -> str:
        await asyncio.sleep(0.2)
        return self.question

    async def close(self) -> None:
        return None


class MockAsr:
    def __init__(self, question: str = _DEFAULT_QUESTION) -> None:
        self.question = question

    async def open(self, sample_rate: int) -> AsrSession:
        return MockAsrSession(self.question)


class MockLlm:
    def __init__(self, answer: str = _DEFAULT_ANSWER, char_delay_s: float = 0.012) -> None:
        self.answer = answer
        self.char_delay_s = char_delay_s
        # 测试替身默认正常结束；要模拟"被截断"就把这改成 "length"。
        self.finish_reason = "stop"

    async def _stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        text = self.answer
        if messages:
            excerpt = _page_excerpt(messages[-1].get("content", ""))
            if excerpt:
                ending = "" if excerpt[-1] in "。！？" else "。"
                text = f"这一页主要讲{excerpt}{ending}简单说，就是把课件里的这段内容讲清楚。"
        for piece in _piecewise(text, 3):
            await asyncio.sleep(self.char_delay_s)
            yield piece

    def stream(
        self, messages: list[dict[str, str]], *, max_tokens: int = 300
    ) -> AsyncIterator[str]:
        return self._stream(messages)


class MockVision:
    """离线测试用的看图替身：一个字都不抄，调用方按"没读到"处理。"""

    async def read(self, image: bytes, *, mime: str = "image/jpeg") -> str:
        return ""


class MockTts:
    def __init__(self, sample_rate: int = 24000, char_ms: int = 95) -> None:
        self.sample_rate = sample_rate
        self.char_ms = char_ms
        self.last_open: tuple[float, float] | None = None

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> TtsTask:
        self.last_open = (rate, pitch)
        return _MockTask(self)


class _MockTask:
    """测试替身的合成任务：送进来多少念多少，收尾后停。"""

    def __init__(self, tts: MockTts) -> None:
        self._tts = tts
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._ended = False

    async def push(self, text: str) -> None:
        if text.strip():
            await self._queue.put(text)

    async def finish(self) -> None:
        if not self._ended:
            self._ended = True
            await self._queue.put(None)

    async def audio(self) -> AsyncIterator[TtsChunk]:
        while True:
            await asyncio.sleep(0.04)
            text = await self._queue.get()
            if text is None:
                return
            for piece in _piecewise(text, 6):
                yield TtsChunk(
                    pcm=_hum(piece, self._tts.sample_rate, self._tts.char_ms),
                    words=_char_timings(piece, self._tts.char_ms),
                )

    async def close(self) -> None:
        await self.finish()


def _piecewise(text: str, size: int) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)]


def _page_excerpt(content: str) -> str:
    match = re.search(r"【当前页】[^\n]*\n(.+?)(?:\n\n|$)", content, re.DOTALL)
    if not match:
        return ""
    raw = re.sub(r"\s+", " ", match.group(1)).strip()
    if len(raw) > 60:
        cut = max((raw.rfind(char) for char in "。！？；"), default=-1)
        raw = raw[: cut + 1] if cut >= 12 else raw[:40]
    return raw


def _char_timings(text: str, char_ms: int) -> list[WordTiming]:
    return [
        WordTiming(text=char, begin_ms=index * char_ms, end_ms=(index + 1) * char_ms)
        for index, char in enumerate(text)
    ]


def _hum(text: str, sample_rate: int, char_ms: int) -> bytes:
    char_samples = int(sample_rate * char_ms / 1000)
    total = max(1, len(text) * char_samples)
    t = np.arange(total, dtype=np.float32) / sample_rate
    phase = 2 * math.pi * 165 * t + 0.6 * np.sin(2 * math.pi * 3.2 * t)
    wave = np.sin(phase) * 0.09
    syllable = np.abs(np.sin(2 * math.pi * 2.8 * t)) ** 0.6
    fade = np.minimum(1.0, np.minimum(np.arange(total), total - np.arange(total)) / 96.0)
    samples = np.clip(wave * syllable * fade * 32767, -32768, 32767).astype(np.int16)
    return samples.tobytes()
