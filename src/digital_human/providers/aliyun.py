from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, WebSocketException
from websockets.protocol import State

from ..config import log
from ..models import DASHSCOPE_BASE_URL, LLM, VISION

# ProviderError 定义在协议层；这里再导出一次，兜住旧的 import 路径。
from .base import ProviderError, TtsChunk, TtsTask
from .openai_compat import OpenAICompatibleEmbed, OpenAICompatibleLlm, OpenAICompatibleVision

DASHSCOPE_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"


def _ws_endpoint() -> str:
    return os.environ.get("DASHSCOPE_WS_URL", DASHSCOPE_WS_URL)


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "user-agent": "digital-human/0.1",
    }


def _header(action: str, task_id: str) -> dict[str, str]:
    return {"action": action, "task_id": task_id, "streaming": "duplex"}


def _event(message: str | bytes) -> tuple[str, dict[str, Any]]:
    data = json.loads(message)
    header = data.get("header") or {}
    return str(header.get("event") or ""), data


def _failed(service: str, data: dict[str, Any]) -> ProviderError:
    header = data.get("header") or {}
    code = header.get("error_code") or "未知错误"
    message = header.get("error_message") or ""
    return ProviderError(f"{service}失败：{code} {message}".strip())


def _connect_error(service: str, exc: Exception) -> ProviderError:
    if isinstance(exc, InvalidStatus):
        status = exc.response.status_code
        if status in (401, 403):
            return ProviderError(
                f"{service}鉴权失败（HTTP {status}）：请确认 Key 有效、已开通百炼语音服务，"
                "且属于华北2（北京）地域",
                kind="auth",
            )
        return ProviderError(f"{service}拒绝连接（HTTP {status}）")
    if isinstance(exc, TimeoutError):
        return ProviderError(f"{service}连接超时，请检查网络", kind="timeout")
    return ProviderError(f"连不上{service}：{exc}", kind="network")


async def _open_ws(service: str, api_key: str, endpoint: str) -> ClientConnection:
    try:
        return await asyncio.wait_for(
            connect(
                endpoint,
                additional_headers=_headers(api_key),
                open_timeout=8,
                close_timeout=2,
                max_size=8 * 1024 * 1024,
            ),
            timeout=10,
        )
    except InvalidStatus as exc:
        raise _connect_error(service, exc) from exc
    except (OSError, TimeoutError, WebSocketException) as exc:
        raise _connect_error(service, exc) from exc


class DashScopeLlm(OpenAICompatibleLlm):
    PROVIDER_ID = "dashscope"
    KIND = LLM

    # 深度档的思考上限。不设上限时难题能想二十多秒（实测 24 秒），
    # 课堂等不起；2048 字思考足够组织多页材料，封顶十几秒。
    THINKING_BUDGET = 2048

    # 第二张表：百炼的两种形态。用哪一种由模型在 catalog 里声明，不按模型名前缀判断。
    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {
        "enable_thinking": {
            "mode": "flat",
            "key": "enable_thinking",
            "value": False,
            "when_on": {"enable_thinking": True},
        },
        # qwen3 带思考上限（不设上限难题能想二十多秒）。
        "enable_thinking_budget": {
            "mode": "flat",
            "key": "enable_thinking",
            "value": False,
            "when_on": {"enable_thinking": True, "thinking_budget": THINKING_BUDGET},
        },
    }

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = DASHSCOPE_BASE_URL,
        timeout_s: float = 20.0,
        thinking: bool = False,
        param_style: str = "",
    ) -> None:
        super().__init__(
            api_key,
            model,
            base_url=base_url,
            timeout_s=timeout_s,
            thinking=thinking,
            param_style=param_style,
        )


class DashScopeVision(OpenAICompatibleVision):
    """看图读字：课件里"字都在图片里"的页，读课件时请它看一遍、把内容抄下来。

    请求形状、错误分类都在 `openai_compat.OpenAICompatibleVision`；这里只留自家归属。
    用哪个模型由调用方决定（见 models/catalog.py 的 VISION 清单）：默认复用
    对话模型本尊（原生多模态），要换更强的专用视觉模型改配置即可，不用动这里。
    """

    PROVIDER_ID = "dashscope"
    KIND = VISION
    BASE_URL = DASHSCOPE_BASE_URL


class DashScopeEmbed(OpenAICompatibleEmbed):
    """按意思找：把资料段落和问题都变成坐标，再在本地比远近。

    请求形状、批次切片、错误分类都在 `openai_compat.OpenAICompatibleEmbed`；
    这里只留自家归属和一次能收几条。
    """

    PROVIDER_ID = "dashscope"
    BASE_URL = DASHSCOPE_BASE_URL
    # 清单里两款的上限取小者：text-embedding-v4 是 10 条、千问 3.7 是 20 条
    # （2026-11-05 照官方同步接口文档核）。发多了直接 400，所以按小的切。
    BATCH = 10


class AliyunAsr:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        endpoint: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint or _ws_endpoint()

    async def open(self, sample_rate: int) -> AliyunAsrSession:
        return AliyunAsrSession(
            api_key=self._api_key,
            model=self._model,
            sample_rate=sample_rate,
            endpoint=self._endpoint,
        )


class AliyunAsrSession:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        sample_rate: int,
        endpoint: str,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._sample_rate = sample_rate
        self._endpoint = endpoint
        self._task_id = str(uuid.uuid4())
        self._ws: ClientConnection | None = None
        self._reader: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._started = asyncio.Event()
        self._finished = asyncio.Event()
        self._error: ProviderError | None = None
        self._finals: dict[int, str] = {}
        self._partial = ""
        self._partial_id = -1
        self._frame_bytes = max(320, int(sample_rate * 0.1) * 2)

    @property
    def partial(self) -> str:
        """到这一刻听懂的全部内容：已说完的句子 + 正在说的那半句。

        松手时通常已经是完整一句话，只差标点。老师说了两句时不能只给后一句——
        「刚才那道题。第二种解法怎么写」少了前半句，拿去提问就没头没尾。
        """
        said = "".join(self._finals[index] for index in sorted(self._finals))
        return said + self._partial

    async def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        await self._ensure_started()
        ws = self._ws
        if ws is None:
            raise ProviderError("语音识别连接还没建立")
        for offset in range(0, len(pcm), self._frame_bytes):
            await ws.send(pcm[offset : offset + self._frame_bytes])

    async def finish(self) -> str:
        await self._ensure_started()
        ws = self._ws
        if ws is None:
            raise ProviderError("语音识别连接还没建立")
        await ws.send(
            json.dumps(
                {"header": _header("finish-task", self._task_id), "payload": {"input": {}}}
            )
        )
        try:
            await asyncio.wait_for(self._finished.wait(), timeout=15)
        except TimeoutError as exc:
            raise ProviderError("语音识别等结果超时") from exc
        if self._error is not None:
            raise self._error
        text = "".join(self._finals[index] for index in sorted(self._finals))
        return (text or self._partial).strip()

    async def close(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    async def _ensure_started(self) -> None:
        if self._ws is not None:
            return
        async with self._connect_lock:
            if self._ws is not None:
                return
            ws = await _open_ws("语音识别", self._api_key, self._endpoint)
            self._ws = ws
            await ws.send(
                json.dumps(
                    {
                        "header": _header("run-task", self._task_id),
                        "payload": {
                            "task_group": "audio",
                            "task": "asr",
                            "function": "recognition",
                            "model": self._model,
                            "parameters": {
                                "format": "pcm",
                                "sample_rate": self._sample_rate,
                            },
                            "input": {},
                        },
                    }
                )
            )
            self._reader = asyncio.create_task(self._read())
            try:
                await asyncio.wait_for(self._started.wait(), timeout=8)
            except TimeoutError as exc:
                await self.close()
                raise ProviderError("语音识别启动超时") from exc
            if self._error is not None:
                raise self._error

    async def _read(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    continue
                try:
                    event, data = _event(message)
                except (json.JSONDecodeError, TypeError):
                    continue
                if event == "task-started":
                    self._started.set()
                elif event == "result-generated":
                    self._consume(data)
                elif event == "task-finished":
                    self._finished.set()
                    return
                elif event == "task-failed":
                    self._error = _failed("语音识别", data)
                    self._finished.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._error = ProviderError(f"语音识别连接中断：{exc}")
        finally:
            self._started.set()
            self._finished.set()

    def _consume(self, data: dict[str, Any]) -> None:
        payload = data.get("payload") or {}
        output = payload.get("output") or {}
        sentence = output.get("sentence") or {}
        text = str(sentence.get("text") or "").strip()
        if not text:
            return
        raw_id = sentence.get("sentence_id")
        sentence_id = int(raw_id) if isinstance(raw_id, int) else len(self._finals)
        if sentence.get("sentence_end"):
            self._finals[sentence_id] = text
            if self._partial_id == sentence_id:
                self._partial = ""
                self._partial_id = -1
        else:
            self._partial = text
            self._partial_id = sentence_id


class CosyVoiceTts:
    # 服务端 60 秒没有新任务会断开；提前自己换一条，免得下一句撞上半死的连接。
    IDLE_RECYCLE_S = 45.0

    def __init__(
        self,
        api_key: str,
        model: str,
        voice: str,
        sample_rate: int = 24000,
        *,
        endpoint: str | None = None,
        volume: int = 60,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._voice = voice
        self._sample_rate = sample_rate
        self._endpoint = endpoint or _ws_endpoint()
        self._volume = volume
        self._ws: ClientConnection | None = None
        self._idle_since = 0.0
        self._lock = asyncio.Lock()

    async def prewarm(self) -> None:
        """按住说话时先把连接热着。连不上不打扰老师，下一句照常重连。"""
        async with self._lock:
            try:
                await self._ensure_ws()
            except Exception as exc:
                log(f"预热语音合成失败 {type(exc).__name__}: {exc}")

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> TtsTask:
        return _CosyTask(self, rate=rate, pitch=pitch)

    async def _take_ws(self) -> ClientConnection:
        # 一条连接按顺序跑多个任务：建连（约 150 毫秒）只付一次。
        async with self._lock:
            return await self._ensure_ws()

    async def _ensure_ws(self) -> ClientConnection:
        ws = self._ws
        if ws is not None:
            if ws.state is State.OPEN and time.monotonic() - self._idle_since < self.IDLE_RECYCLE_S:
                return ws
            self._drop(ws)
        self._ws = await _open_ws("语音合成", self._api_key, self._endpoint)
        self._idle_since = time.monotonic()
        return self._ws

    def _drop(self, ws: ClientConnection) -> None:
        if self._ws is ws:
            self._ws = None
        with contextlib.suppress(Exception):
            asyncio.get_running_loop().create_task(ws.close())

    async def _wait_started(self, ws: ClientConnection) -> None:
        while True:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=10)
            except TimeoutError as exc:
                raise ProviderError("语音合成启动超时") from exc
            if isinstance(message, bytes):
                continue
            try:
                event, data = _event(message)
            except (json.JSONDecodeError, TypeError) as exc:
                raise ProviderError("语音合成返回了无法解析的消息") from exc
            if event == "task-started":
                return
            if event == "task-failed":
                raise _failed("语音合成", data)

    async def _audio(self, ws: ClientConnection) -> AsyncIterator[TtsChunk]:
        while True:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=20)
            except TimeoutError as exc:
                raise ProviderError("语音合成等声音超时") from exc
            if isinstance(message, bytes):
                if message:
                    yield TtsChunk(pcm=bytes(message))
                continue
            try:
                event, data = _event(message)
            except (json.JSONDecodeError, TypeError) as exc:
                raise ProviderError("语音合成返回了无法解析的消息") from exc
            if event == "task-finished":
                return
            if event == "task-failed":
                raise _failed("语音合成", data)


class _CosyTask:
    """一条合成任务：第一句话送进来才发 run-task。

    以前每句话各开一个任务、各自收尾，句子之间因此隔着一小段；整段回答共用
    这一个任务，服务端会把连着送进来的碎片接成连贯的语音，只在最后收一次尾。
    """

    def __init__(self, owner: CosyVoiceTts, *, rate: float = 1.0, pitch: float = 1.0) -> None:
        self._owner = owner
        self._rate = rate
        self._pitch = pitch
        self._task_id = str(uuid.uuid4())
        self._ws: ClientConnection | None = None
        self._done = False

    async def push(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        await self._send(await self._start(), "continue-task", {"input": {"text": text}})

    async def finish(self) -> None:
        if self._ws is None:
            return
        await self._send(self._ws, "finish-task", {"input": {}})

    async def audio(self) -> AsyncIterator[TtsChunk]:
        ws = self._ws
        if ws is None:
            return
        # 云端二进制帧会切在半个采样中间（奇数长度）；下游按 int16 解析会抛 ValueError。
        # 把多出来的那个字节攒到下一帧前面，保证吐出去的每一块都是偶数长度。
        pending = b""
        try:
            async for chunk in self._owner._audio(ws):
                data = pending + chunk.pcm
                cut = len(data) - (len(data) % 2)
                pending, data = data[cut:], data[:cut]
                if data:
                    yield TtsChunk(pcm=data, words=chunk.words)
        except (WebSocketException, OSError) as exc:
            self._owner._drop(ws)
            raise ProviderError(f"语音合成连接中断：{exc}") from exc
        self._done = True
        self._owner._idle_since = time.monotonic()

    async def close(self) -> None:
        ws = self._ws
        if ws is None:
            return
        if self._done:
            self._owner._idle_since = time.monotonic()
            return
        # 半截任务留在连接上，下一条任务会先读到它的音频：整条连接丢掉重连
        self._owner._drop(ws)

    async def _start(self) -> ClientConnection:
        if self._ws is not None:
            return self._ws
        ws = await self._owner._take_ws()
        self._ws = ws
        try:
            await ws.send(
                json.dumps(
                    {
                        "header": _header("run-task", self._task_id),
                        "payload": {
                            "task_group": "audio",
                            "task": "tts",
                            "function": "SpeechSynthesizer",
                            "model": self._owner._model,
                            "parameters": {
                                "text_type": "PlainText",
                                "voice": self._owner._voice,
                                "format": "pcm",
                                "sample_rate": self._owner._sample_rate,
                                "volume": self._owner._volume,
                                "rate": self._rate,
                                "pitch": self._pitch,
                                "enable_ssml": False,
                            },
                            "input": {},
                        },
                    }
                )
            )
            await self._owner._wait_started(ws)
        except BaseException:
            self._ws = None
            self._owner._drop(ws)
            raise
        return ws

    async def _send(
        self, ws: ClientConnection, action: str, payload: dict[str, Any]
    ) -> None:
        try:
            await ws.send(
                json.dumps({"header": _header(action, self._task_id), "payload": payload})
            )
        except (WebSocketException, OSError) as exc:
            self._owner._drop(ws)
            raise ProviderError(f"语音合成连接中断：{exc}") from exc
