"""没有这项服务的平台：给一个"明说不支持"的占位，绝不借用别家的顶上。

为什么要有占位：`build_providers` 一次要交三件东西，而某家可能只接了对话。
返回 `None` 会让上层以为"还没准备好"；回落到默认厂商则会悄悄用另一家、另一把 Key。
占位对象一被使用就抛 `ProviderError`，把"这家没接"当场说清楚。
"""

from __future__ import annotations

from .base import Asr, AsrSession, ProviderError, Tts, TtsTask


class _Unsupported:
    _WORD = "这项服务"

    def __init__(self, platform_name: str, reason: str = "") -> None:
        self._platform_name = platform_name
        self._reason = reason

    def _refuse(self) -> ProviderError:
        if self._reason:
            return ProviderError(self._reason, kind="auth")
        return ProviderError(
            f"{self._platform_name}{self._WORD}：这家还没接，先在设置里换回去", kind="other"
        )


class UnsupportedAsr(_Unsupported, Asr):
    _WORD = "不能识别语音"

    async def open(self, sample_rate: int) -> AsrSession:
        raise self._refuse()


class UnsupportedTts(_Unsupported, Tts):
    _WORD = "不能合成语音"

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> TtsTask:
        raise self._refuse()
