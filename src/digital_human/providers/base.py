from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class WordTiming:
    text: str
    begin_ms: float
    end_ms: float


@dataclass
class TtsChunk:
    pcm: bytes
    words: list[WordTiming] = field(default_factory=list)


class ProviderError(RuntimeError):
    """云端服务失败时给老师看的中文原因。

    `kind` 的取值与文案见 `providers/errors.py` 的两张表：quota（额度用完）/
    overdue（欠费）/ not_opened（模型没开通）/ auth（Key、权限）/ rate_limited
    （限流，可重试）/ server（服务商暂时故障）/ network（网络断了）/
    timeout（请求超时）/ unknown（其余）。
    定义放在协议层，业务层只依赖这里，不必为了 catch 一个错误去 import 某一家的实现。
    """

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


class ModelSource(Protocol):
    """装配 provider 需要的最小输入：这一轮用哪家、哪个型号、拿哪把 Key、怎么念。

    `config.Settings` 结构上就满足它——装配层只声明自己要哪几样，不去认识"整个配置
    对象"。`providers/` 因此不必 import 配置层，加一家平台时也只用盯这张小清单。
    """

    mock: bool
    brain_platform: str
    voice_platform: str
    model: str
    vision_model: str
    asr_model: str
    tts_model: str
    embed_model: str
    tts_voice: str
    tts_volume: int
    output_sample_rate: int
    answer_style: str
    api_key: str | None

    def key_for(self, platform_id: str) -> str:
        """这一家自己的那把 Key；没有就返回空串，绝不借别家的。"""
        ...


class AsrSession(Protocol):
    @property
    def partial(self) -> str:
        """目前为止的中间识别结果。

        流式识别在说话过程中就会不停更新这里。松手时它通常已经是一句完整的话，
        只差标点——用它先起跑，可以省掉等服务端收尾的大半秒。
        不支持的实现返回空串即可。
        """
        ...

    async def push(self, pcm: bytes) -> None: ...

    async def finish(self) -> str: ...

    async def close(self) -> None: ...


class Asr(Protocol):
    async def open(self, sample_rate: int) -> AsrSession: ...


class Llm(Protocol):
    def stream(
        self, messages: list[dict[str, str]], *, max_tokens: int = 300
    ) -> AsyncIterator[str]: ...


class TtsTask(Protocol):
    """一次回答的合成任务：说一句送一句，最后统一收尾。

    服务端按整句合成，所以连着送进去的碎片会接成连贯的语音，而不是一句一顿。
    第一句话送进来之前不该真正建任务——这一轮没出话就不该占服务端。
    """

    async def push(self, text: str) -> None: ...

    async def finish(self) -> None: ...

    def audio(self) -> AsyncIterator[TtsChunk]: ...

    async def close(self) -> None: ...


class Tts(Protocol):
    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> TtsTask:
        """rate/pitch 是倍率（1.0 为原样），一条合成任务一个值，开任务时生效。"""
        ...


class Vision(Protocol):
    """看图读字：给一张课件页的图片，返回图里的文字（和内容描述）。

    只在课前读课件时用，上课问答链路不碰它。
    """

    async def read(self, image: bytes, *, mime: str = "image/jpeg") -> str: ...


class Embedder(Protocol):
    """按意思找用的坐标服务：一批文字进、一批坐标（向量）出。

    一次能收几条各家不一样（百炼 V4 是 10 条），批次怎么切由实现自己处理——
    调用方只管把这一份资料的段落一次交出去，不许到处记"这家只能发十条"。
    算出来的坐标只在内存里待着，绝不落盘（D29：落盘就得按文件指纹认"这份算过
    没有"，等于把刚拆掉的那把身份钥匙装回去）。
    """

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class EmbedSetup:
    """坐标服务装配的结论：能不能按意思找，以及要告诉老师的那一句。

    `embedder` 为 None **不是错误**——按口径就该退回按字找，课照上（D31）。
    `notice` 只在两种情况下非空：借了别家的 Key、或者这家压根没有这服务。
    正常配好时是空串，别每轮都啰嗦一句"我在按意思找"。
    """

    embedder: Embedder | None = None
    notice: str = ""
