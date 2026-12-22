"""模型清单与解析：换模型不该再改代码。

规则三条——没选给默认、清单外的名字原样保留、老师手填的对话地址优先。
默认值必须落在清单里，否则界面上会出现"选不到的默认"。
"""

from __future__ import annotations

from digital_human.models import (
    ASR,
    KINDS,
    LLM,
    TTS,
    VISION,
    default_model,
    find,
    options,
    resolve_model,
)


def test_every_kind_has_a_default_that_is_on_the_list() -> None:
    for kind in KINDS:
        assert options(kind), f"{kind} 一个可选模型都没有"
        assert find(kind, default_model(kind)) is not None, f"{kind} 的默认值不在清单里"


def test_blank_model_falls_back_to_the_default() -> None:
    choice = resolve_model(LLM, "")
    assert choice.model == default_model(LLM)
    assert choice.custom is False
    assert choice.platform_name


def test_unknown_name_is_kept_as_custom() -> None:
    """清单外的名字不能吞掉：老师手填别家的模型，得原样发出去。"""
    choice = resolve_model(LLM, "some-new-model-2026")
    assert choice.model == "some-new-model-2026"
    assert choice.custom is True
    assert choice.option is None
    assert "清单外" in choice.describe()


def test_platform_default_address_is_used_when_nothing_is_typed() -> None:
    choice = resolve_model(LLM, default_model(LLM))
    assert choice.base_url.startswith("https://")


def test_vision_and_tts_resolve_independently() -> None:
    """四类各存各的：选了看图模型不会连带改对话模型。"""
    vision = resolve_model(VISION, "qwen3-vl-plus")
    tts = resolve_model(TTS, default_model(TTS))
    asr = resolve_model(ASR, default_model(ASR))
    assert vision.model == "qwen3-vl-plus"
    assert tts.kind == TTS
    assert asr.kind == ASR
    assert vision.custom is False
