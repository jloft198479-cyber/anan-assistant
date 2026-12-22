"""边说边识别：按住说话的过程中，每一块音频立刻送进 ASR 会话。

原来的做法是录完整段再上传：老师说 10 秒的话，松手后要把这 10 秒音频重新传一遍、
再识别一遍，体感两三秒才出声。实测（`.tmp/latency.py`）LLM 首字 0.8 秒、TTS 首块
0.9 秒都不是瓶颈，真正吃时间的就是这段"回放式"识别。

现在按住的每一刻都在往里推，松手时只等最后几百毫秒。

三条线程要咬在一起，这里也是唯一知道它们怎么咬的地方：

- 音频线程：每 30 毫秒喊一次 `feed()`，绝不能阻塞，更不能碰网络；
- 事件循环线程：一个协程独占 session，严格按顺序 `push`；
- 界面线程：按下时 `start()`，松手后由事件循环里的 `finish()` 投结束哨兵并取结果。

音频线程与事件循环之间用 asyncio 队列过渡（`call_soon_threadsafe` 入队），
所以 `feed()` 从哪个线程调都安全。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from typing import Any

from .providers.base import Asr

# 结束哨兵。真实的音频块不会是空的，所以用它当"说完了"的暗号最省事。
_END = b""


class LiveAsr:
    """一次「按住说话」的识别会话。每次按下新建一个，松手后作废。

    只管一件事：把录音过程中进来的字节，按到达顺序喂给云端，最后交出文本。
    不碰界面、不碰播放、不碰模型——那些是 voice 层的事。
    """

    def __init__(self, asr: Asr, sample_rate: int, loop: asyncio.AbstractEventLoop) -> None:
        self._asr = asr
        self._sample_rate = sample_rate
        self._loop = loop
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._future: Future[str] | None = None
        self._session: Any = None

    # ---------- 对外 ----------

    def latest(self) -> str:
        """目前为止的中间识别结果。

        松手后约四分之一秒它会补完尾巴和标点（0ms 时还缺最后一个词）；
        语音层的宽限就是掐着这个点设计的。还没识别出东西时返回空串。
        """
        session = self._session
        return session.partial if session is not None else ""

    def start(self) -> None:
        self._future = asyncio.run_coroutine_threadsafe(self._consume(), self._loop)

    def feed(self, pcm: bytes) -> None:
        """音频线程调用。只入队，不阻塞、不碰网络。"""
        if not pcm:
            return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, pcm)
        except RuntimeError:
            pass  # 事件循环已关，这条音频丢掉就行，不值得惊动界面

    def cancel(self) -> None:
        """按下就作废（误触、太短、被打断）。

        不在这里清空队列：取消的是那个协程，它的 finally 会关掉会话。
        """
        if self._future is not None:
            self._future.cancel()

    async def finish(self) -> str:
        """投结束哨兵并等结果。

        哨兵走 `call_soon_threadsafe` 而不是直接 put：队列是事件循环侧的物件，
        从别的线程（或别的循环）直接 put 会丢唤醒——实测踩过，松手后干等 18 秒。
        现在从哪个线程 await 都对。

        松手那一刻已经在队列里的音频会先被推完，然后才轮到哨兵——顺序由队列保证，
        调用方不用自己数还剩几块。
        """
        future = self._future
        if future is None:
            raise RuntimeError("LiveAsr 没 start() 就 finish()")
        self._loop.call_soon_threadsafe(self._queue.put_nowait, _END)
        return await asyncio.wrap_future(future)

    # ---------- 内部 ----------

    async def _consume(self) -> str:
        session = await self._asr.open(self._sample_rate)
        self._session = session
        try:
            while True:
                pcm = await self._queue.get()
                if pcm is _END:
                    return await session.finish()
                await session.push(pcm)
        finally:
            await session.close()
