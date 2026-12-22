"""模型接入的工厂：按配置里的脑子/语音两个包造出 provider，业务层只认协议。

五张表（对话 / 看图 / 识别 / 合成 / 按意思找）各管一类的「厂商id → 构造器」，是"换一家"的
唯一入口：加一家平台，往对应表里加一行，业务层一行不动。装配前先看 `models.catalog` 的
能力声明——缺这项能力就当场说"这家不支持 X"，不等到调用才炸，也绝不借用别家顶上。
唯一的例外是坐标服务（`build_embedder`）：它跟脑子解耦，脑子那家没有这服务时可以
借另一家**已有**的 Key；借不到就不配，退回按字找（D30/D31）。

装配层的输入是 `base.ModelSource`（"要用哪家、哪个型号、拿哪把 Key"这十几样），不是
配置对象本身：`config.Settings` 结构上满足它，这里却不 import 它——底层因此不认识的
"形象、快捷键、窗口"这些东西就不会顺着装配流进来。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from ..models import (
    ASR,
    EMBED,
    LLM,
    TTS,
    VISION,
    ModelChoice,
    default_model,
    default_platform,
    embed_platform,
    platforms,
    resolve_model,
    supports,
)
from ..models import platform as platform_of
from .base import (
    Asr,
    Embedder,
    EmbedSetup,
    Llm,
    ModelSource,
    ProviderError,
    Tts,
    TtsChunk,
    Vision,
    WordTiming,
)
from .errors import error_hint
from .mock import MockAsr, MockLlm, MockTts, MockVision
from .unsupported import UnsupportedAsr, UnsupportedTts

__all__ = [
    "Asr",
    "EmbedSetup",
    "Embedder",
    "Llm",
    "ProviderError",
    "Tts",
    "TtsChunk",
    "Vision",
    "WordTiming",
    "build_embedder",
    "build_providers",
    "build_vision",
    "error_hint",
]

# 深度档要先想再答，实测难题能想二十多秒；沿用快档的 20 秒会把整轮直接判超时。
DEEP_LLM_TIMEOUT_S = 45.0
FAST_LLM_TIMEOUT_S = 20.0

_Builder = Callable[[ModelSource, ModelChoice, str], object]

# 缺这类能力时给老师的一句话，接在平台名后面用。
_UNSUPPORTED_WORDS = {
    LLM: "不能对话",
    VISION: "看不了图",
    ASR: "不能识别语音",
    TTS: "不能合成语音",
    EMBED: "不能按意思找",
}


def _thinking(source: ModelSource, choice: ModelChoice) -> bool:
    """深度档统一开思考；模型自己在 catalog 里声明默认开的也开。"""
    return source.answer_style == "deep" or bool(choice.option and choice.option.thinking)


def _model_name(source: ModelSource, kind: str) -> str:
    """这一类该用配置里哪个型号名——五个类别的接线只允许存在这一处。

    为什么收成一处：接线散在各调用点时，接错线**不会报错**。`_assemble` 只在名字属于
    **别家平台**时才落回这家的默认款；同一家的另一个类别（把嘴的名字给耳朵）、或者清单里
    根本查不到的名字，都原样塞进这一类的客户端，构造期一声不响。收在这儿，能接错的地方
    只剩一处，调用点与函数内部各有一条测试盯着。
    """
    if kind == LLM:
        return source.model
    if kind == VISION:
        return source.vision_model
    if kind == ASR:
        return source.asr_model
    if kind == TTS:
        return source.tts_model
    if kind == EMBED:
        return source.embed_model
    raise ProviderError(f"装配层不认识服务类别「{kind}」：不知道该读哪个型号字段", kind="other")


def _dashscope_llm(source: ModelSource, choice: ModelChoice, key: str) -> Llm:
    from .aliyun import DashScopeLlm

    thinking = _thinking(source, choice)
    return DashScopeLlm(
        api_key=key,
        model=choice.model,
        base_url=choice.base_url,
        thinking=thinking,
        timeout_s=DEEP_LLM_TIMEOUT_S if thinking else FAST_LLM_TIMEOUT_S,
    )


def _ark_llm(source: ModelSource, choice: ModelChoice, key: str) -> Llm:
    from .ark import ArkLlm

    thinking = _thinking(source, choice)
    return ArkLlm(
        api_key=key,
        model=choice.model,
        base_url=choice.base_url,
        timeout_s=DEEP_LLM_TIMEOUT_S if thinking else FAST_LLM_TIMEOUT_S,
        thinking=thinking,
    )


def _dashscope_vision(source: ModelSource, choice: ModelChoice, key: str) -> Vision:
    from .aliyun import DashScopeVision

    return DashScopeVision(key, choice.model, base_url=choice.base_url)


def _deepseek_llm(source: ModelSource, choice: ModelChoice, key: str) -> Llm:
    from .deepseek import DeepSeekLlm

    thinking = _thinking(source, choice)
    return DeepSeekLlm(
        api_key=key,
        model=choice.model,
        base_url=choice.base_url,
        timeout_s=DEEP_LLM_TIMEOUT_S if thinking else FAST_LLM_TIMEOUT_S,
        thinking=thinking,
    )


def _deepseek_vision(source: ModelSource, choice: ModelChoice, key: str) -> Vision:
    from .deepseek import DeepSeekVision

    return DeepSeekVision(key, choice.model, base_url=choice.base_url)


def _dashscope_asr(source: ModelSource, choice: ModelChoice, key: str) -> Asr:
    from .aliyun import AliyunAsr

    return AliyunAsr(api_key=key, model=choice.model)


def _dashscope_tts(source: ModelSource, choice: ModelChoice, key: str) -> Tts:
    from .aliyun import CosyVoiceTts

    return CosyVoiceTts(
        api_key=key,
        model=choice.model,
        voice=source.tts_voice,
        sample_rate=source.output_sample_rate,
        volume=source.tts_volume,
    )


def _dashscope_embed(source: ModelSource, choice: ModelChoice, key: str) -> Embedder:
    from .aliyun import DashScopeEmbed

    return DashScopeEmbed(api_key=key, model=choice.model, base_url=choice.base_url)


# 五张表：类别 → 厂商 id → 构造器。要接第三家，就往对应表里加一行。
_BUILDERS: dict[str, dict[str, _Builder]] = {
    LLM: {"dashscope": _dashscope_llm, "ark": _ark_llm, "deepseek": _deepseek_llm},
    VISION: {"dashscope": _dashscope_vision, "deepseek": _deepseek_vision},
    ASR: {"dashscope": _dashscope_asr},
    TTS: {"dashscope": _dashscope_tts},
    EMBED: {"dashscope": _dashscope_embed},
}


def _refuse(info_name: str, kind: str) -> ProviderError:
    return ProviderError(
        f"{info_name}{_UNSUPPORTED_WORDS[kind]}：这家还没接，先在设置里换回去", kind="other"
    )


def _assemble(source: ModelSource, kind: str, platform_id: str, model_name: str) -> object:
    """按指定平台装一件 provider：先认平台，再查能力，再查 Key，最后才建客户端。

    脑子（对话/看图）走 `brain_platform`，嘴和耳朵（识别/合成）走 `voice_platform`；
    每件只取自己那家的 Key，绝不拿另一家的顶上。型号名由调用方按类别点名给，
    这里不再"用一个字典猜字段名"。
    """
    if platform_id not in {item.id for item in platforms()}:
        # 平台 id 打错不许静默变第一家（那等于拿别家的地址顶上去），默认拒绝。
        raise ProviderError(
            f"设置里的平台「{platform_id}」不认识：先在设置里重选一家", kind="other"
        )
    info = platform_of(platform_id)
    if not supports(kind, platform_id):
        raise _refuse(info.name, kind)
    key = source.key_for(platform_id)
    if not key and platform_id == source.brain_platform:
        # 启动/命令行临时传进来的那把只归脑子那家；别家不许借。
        key = str(source.api_key or "").strip()
    if not key:
        raise ProviderError(f"{info.name}还没填 Key：先在设置里填上再开课", kind="auth")
    builder = _BUILDERS.get(kind, {}).get(platform_id)
    if builder is None:
        raise _refuse(info.name, kind)

    # 地址只从预设来；老师不填网址，换平台也不会被上一家的地址顶掉。
    choice = resolve_model(kind, model_name, platform_id=platform_id)
    if choice.platform_id != platform_id:
        # 配置里存的是别家的型号名：改用这家的默认，别拿 A 的名字去问 B。
        choice = resolve_model(
            kind, default_model(kind, platform_id), platform_id=platform_id
        )
    return builder(source, choice, key)


def _has_key(source: ModelSource, platform_id: str) -> bool:
    """这一家有没有自己的 Key；脑子那家允许用启动时临时传进来的那把。"""
    if source.key_for(platform_id):
        return True
    return platform_id == source.brain_platform and bool(source.api_key)


def build_providers(source: ModelSource) -> tuple[Asr, Llm, Tts]:
    """装对话/识别/合成三件。

    对话走脑子那家；识别和合成走语音那家。语音那家缺哪一门、或者没填 Key，
    就给"明说不支持"的占位——不回落到别家、不借别家的 Key，也不让整只桌宠一起哑。
    """
    if source.mock:
        # 只有测试会走到这里（产品里没有演示模式了）：三个假服务商，不出网。
        return MockAsr(), MockLlm(), MockTts(source.output_sample_rate)

    brain_id = source.brain_platform or default_platform()
    voice_id = source.voice_platform or brain_id
    voice_info = platform_of(voice_id)
    no_key = f"{voice_info.name}还没填 Key：语音先关掉，用打字提问"
    asr: Asr = (
        cast(Asr, _assemble(source, ASR, voice_id, _model_name(source, ASR)))
        if supports(ASR, voice_id) and _has_key(source, voice_id)
        else UnsupportedAsr(
            voice_info.name, no_key if supports(ASR, voice_id) else ""
        )
    )
    llm = cast(Llm, _assemble(source, LLM, brain_id, _model_name(source, LLM)))
    tts: Tts = (
        cast(Tts, _assemble(source, TTS, voice_id, _model_name(source, TTS)))
        if supports(TTS, voice_id) and _has_key(source, voice_id)
        else UnsupportedTts(
            voice_info.name, no_key if supports(TTS, voice_id) else ""
        )
    )
    return asr, llm, tts


def build_vision(source: ModelSource) -> Vision:
    """读课件用的看图 provider；走脑子那家，看不了图就抛 ProviderError，由调用方决定跳过。"""
    if source.mock:
        return MockVision()
    brain_id = source.brain_platform or default_platform()
    return cast(Vision, _assemble(source, VISION, brain_id, _model_name(source, VISION)))


def build_embedder(source: ModelSource) -> EmbedSetup:
    """装"按意思找"那一路；装不成就是 None，**不抛错**（D31：不许因为没坐标服务把课堵上）。

    哪家有这个服务问 `catalog.embed_platform`（脑子那家有就用它，没有就找接了这类的
    那家），界面也问同一个函数，不许各挑一家。这里只多做一件事：**借别家 Key 时说一句**，
    借不到就不配、退回按字找。正常用脑子那家时一声不响。
    """
    if source.mock:
        return EmbedSetup()
    brain_id = source.brain_platform or default_platform()
    host = embed_platform(brain_id)
    if host is None:
        return EmbedSetup()
    brain_name = platform_of(brain_id).name
    if host.id != brain_id:
        if not _has_key(source, host.id):
            return EmbedSetup(
                notice=f"《{brain_name}》没有按意思找，先按字找；"
                       f"要按意思找，得填《{host.name}》的 Key"
            )
        embedder = cast(Embedder, _assemble(source, EMBED, host.id, _model_name(source, EMBED)))
        return EmbedSetup(
            embedder=embedder,
            notice=f"按意思找借了《{host.name}》的 Key：脑子还是你选的《{brain_name}》",
        )
    embedder = cast(Embedder, _assemble(source, EMBED, host.id, _model_name(source, EMBED)))
    return EmbedSetup(embedder=embedder)
