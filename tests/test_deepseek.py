"""第三家脑子 DeepSeek 的接入断言。

只测"我们能不能把它接对"，不测它的回答质量：
- 预设：地址只从 catalog 来、出厂默认没被顶掉；
- 参数形态：快档必须显式关思考（实测它默认开，可见首字 1.00 秒 vs 关后 0.75 秒）；
- 看图必须关思考（实测不关时 1200 token 全花在思考上、可见输出 0 字、白等 5.8 秒）；
- Key 只取自己那把，绝不借百炼的；
- 402 余额不足要说"去充值"，不能说"Key 无效"。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from digital_human import config
from digital_human.models import LLM, VISION, catalog, resolve_model
from digital_human.providers import (
    _BUILDERS,
    DEEP_LLM_TIMEOUT_S,
    FAST_LLM_TIMEOUT_S,
    ProviderError,
    build_providers,
    build_vision,
)
from digital_human.providers.deepseek import DeepSeekLlm, DeepSeekVision
from digital_human.providers.errors import classify, error_hint
from digital_human.providers.openai_compat import OpenAICompatibleLlm, OpenAICompatibleVision


def _settings(**kwargs):
    base = {
        "brain_platform": "deepseek",
        "voice_platform": "dashscope",
        "api_key": "",
        "provider_keys": {"deepseek": "ds-test", "dashscope": "sk-test"},
        "mock": False,
    }
    base.update(kwargs)
    return config.Settings(**base)


class _EmptyStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class _Reply:
    """非流式那一路的返回形状（看图用的）。"""

    def __init__(self, text: str = "页面上写着：分数比较") -> None:
        message = SimpleNamespace(content=text)
        self.choices = [SimpleNamespace(message=message, finish_reason="stop")]


def _drain(llm):
    async def go():
        async for _ in llm.stream([{"role": "user", "content": "hi"}], max_tokens=8):
            pass

    asyncio.run(go())


class _FakeClient:
    """接住建客户端与发请求两处参数，不真联网。"""

    def __init__(self, captured: dict, **kwargs) -> None:
        self._captured = captured
        captured["init"] = kwargs
        self.chat = self
        self.completions = self

    async def create(self, **kwargs):
        self._captured["create"] = kwargs
        return _EmptyStream() if kwargs.get("stream") else _Reply()


def _capture(monkeypatch, captured: dict) -> None:
    def build(*args, **kwargs):
        return _FakeClient(captured, **kwargs)

    monkeypatch.setattr("digital_human.providers.openai_compat.AsyncOpenAI", build)


# ---------- 预设与解析 ----------


def test_deepseek_is_a_brain_platform_with_no_voice() -> None:
    ids = [item.id for item in catalog.platforms()]
    assert ids == ["dashscope", "ark", "deepseek"]
    # 出厂默认仍是第一家：加一家不许把老师的默认体验换掉。
    assert catalog.default_platform() == "dashscope"
    assert catalog.supports(LLM, "deepseek")
    assert catalog.supports(VISION, "deepseek")
    assert not catalog.supports(catalog.ASR, "deepseek")
    assert not catalog.supports(catalog.TTS, "deepseek")
    assert catalog.streams(LLM, "deepseek")


def test_deepseek_resolves_to_its_own_address_and_default() -> None:
    choice = resolve_model(LLM, "", platform_id="deepseek")
    assert choice.model == "deepseek-flash"
    assert choice.base_url == "https://api.deepseek.com"
    assert choice.platform_id == "deepseek"
    vision = resolve_model(VISION, "", platform_id="deepseek")
    assert vision.model == "deepseek-flash"


def test_vision_list_only_has_the_model_that_reads_images() -> None:
    """v4-pro 官方不支持图像：它只许出现在答题清单里。"""
    vision_ids = [item.id for item in catalog.options(VISION, "deepseek")]
    assert vision_ids == ["deepseek-flash"]
    llm_ids = [item.id for item in catalog.options(LLM, "deepseek")]
    assert "deepseek-v4-pro" in llm_ids


# ---------- 思考开关（快/深两档） ----------


def test_fast_style_turns_thinking_off() -> None:
    body = DeepSeekLlm(api_key="ds-test", model="deepseek-flash")._extra_body()
    assert body == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in body


def test_deep_style_turns_thinking_on_with_effort() -> None:
    body = DeepSeekLlm(
        api_key="ds-test", model="deepseek-flash", thinking=True
    )._extra_body()
    assert body == {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}


def test_request_body_really_carries_the_switch(monkeypatch) -> None:
    captured: dict = {}
    _capture(monkeypatch, captured)
    for thinking, expected in (
        (False, {"thinking": {"type": "disabled"}}),
        (True, {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
    ):
        llm = DeepSeekLlm(api_key="ds-test", model="deepseek-flash", thinking=thinking)
        captured.clear()
        monkeypatch.setattr(llm._client.chat.completions, "create", _FakeClient(captured).create)
        _drain(llm)
        assert captured["create"]["extra_body"] == expected


def test_deepseek_llm_stays_a_thin_subclass() -> None:
    """请求与流式解析都在公共底座里，这一层只留自家差异。"""
    assert issubclass(DeepSeekLlm, OpenAICompatibleLlm)
    assert DeepSeekLlm.stream is OpenAICompatibleLlm.stream
    assert issubclass(DeepSeekVision, OpenAICompatibleVision)


# ---------- 看图：必须显式关思考 ----------


def test_vision_always_asks_for_no_thinking(monkeypatch) -> None:
    """不关思考的话，预算全烧在 reasoning 上、可见输出一个字没有（实测过）。"""
    captured: dict = {}
    _capture(monkeypatch, captured)
    vision = DeepSeekVision("ds-test", "deepseek-flash")
    asyncio.run(vision.read(b"fake-bytes", mime="image/png"))
    sent = captured["create"]
    assert sent["extra_body"] == {"thinking": {"type": "disabled"}}
    blocks = sent["messages"][0]["content"]
    assert blocks[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_dashscope_vision_still_sends_no_extra_body(monkeypatch) -> None:
    """抽公共底座不许改变老行为：百炼一个多余参数都不发。"""
    from digital_human.providers.aliyun import DashScopeVision

    captured: dict = {}
    _capture(monkeypatch, captured)
    vision = DashScopeVision("sk-test", "qwen3.8-flash")
    asyncio.run(vision.read(b"fake-bytes"))
    assert captured["create"].get("extra_body") in (None, {})


# ---------- 装配与 Key 分槽 ----------


def test_deepseek_builders_are_registered() -> None:
    assert "deepseek" in _BUILDERS[LLM]
    assert "deepseek" in _BUILDERS[VISION]


def test_brain_on_deepseek_voice_stays_on_its_own_platform() -> None:
    asr, llm, tts = build_providers(_settings())
    assert isinstance(llm, DeepSeekLlm)
    assert type(asr).__name__ == "AliyunAsr"
    assert type(tts).__name__ == "CosyVoiceTts"
    assert isinstance(build_vision(_settings()), DeepSeekVision)


def test_deepseek_refuses_to_borrow_another_vendor_key() -> None:
    with pytest.raises(ProviderError) as caught:
        build_providers(
            _settings(provider_keys={"dashscope": "sk-test"}, api_key="")
        )
    assert "还没填 Key" in str(caught.value)


def test_fast_and_deep_take_their_own_timeouts(monkeypatch) -> None:
    captured: dict = {}
    _capture(monkeypatch, captured)
    build_providers(_settings(answer_style="fast"))
    assert captured["init"]["timeout"] == FAST_LLM_TIMEOUT_S
    build_providers(_settings(answer_style="deep"))
    assert captured["init"]["timeout"] == DEEP_LLM_TIMEOUT_S


# ---------- 错误分类 ----------


def test_402_is_balance_not_bad_key() -> None:
    body = {"error": {"code": "invalid_request_error", "message": "Insufficient Balance"}}
    info = classify(402, body, "deepseek")
    assert info.kind == "overdue"
    assert "充值" in error_hint(info.kind, "DeepSeek")


def test_401_and_429_read_as_usual() -> None:
    assert classify(401, {"error": {"code": "invalid_request_error"}}, "deepseek").kind == "auth"
    assert classify(429, {}, "deepseek").kind == "rate_limited"


# ---------- 手填清单外的名字：开关不许退成"什么都不发" ----------


def test_custom_model_name_still_turns_thinking_off() -> None:
    """这家默认就开思考：清单外的手填名字若退成空形态，一个参数都不发→反而开思考。"""
    llm = DeepSeekLlm(api_key="ds-test", model="deepseek-某款新出的")
    assert llm._extra_body() == {"thinking": {"type": "disabled"}}
    vision = DeepSeekVision("ds-test", "deepseek-某款新出的")
    assert vision._extra_body() == {"thinking": {"type": "disabled"}}


def test_vision_client_points_at_deepseek_not_dashscope(monkeypatch) -> None:
    """装配出来的看图客户端，地址必须是这家的预设（别被上一家顶掉）。"""
    captured: dict = {}
    _capture(monkeypatch, captured)
    vision = build_vision(_settings(answer_style="fast"))
    assert isinstance(vision, DeepSeekVision)
    assert captured["init"]["base_url"] == "https://api.deepseek.com"
    assert captured["init"]["api_key"] == "ds-test"


# ---------- 平台级默认参数形态：真源在清单，不在 provider 类上 ----------


def test_platform_default_param_style_is_declared_in_the_catalog() -> None:
    """"这家所有型号共用哪套开关"是清单里的事实：加一家只改 catalog，别处不藏。"""
    assert catalog.platform("deepseek").param_style_defaults == {LLM: "thinking", VISION: "thinking"}
    # 另两家没声明＝行为一字不变（清单外的手填名字照旧一个多余参数都不发）。
    assert catalog.platform("ark").param_style_defaults == {}
    assert catalog.platform("dashscope").param_style_defaults == {}


def test_other_platforms_keep_sending_nothing_for_unknown_names() -> None:
    """反向锁：把默认搬进清单之后，没声明的家不许跟着变。"""
    from digital_human.providers.aliyun import DashScopeLlm
    from digital_human.providers.ark import ArkLlm

    assert catalog.model_param_style(LLM, "某家新出的名字", platform_id="ark") == ""
    assert catalog.model_param_style(LLM, "某家新出的名字", platform_id="dashscope") == ""
    assert ArkLlm(api_key="k", model="某家新出的名字")._extra_body() is None
    assert DashScopeLlm(api_key="k", model="某家新出的名字")._extra_body() is None


def test_provider_classes_do_not_carry_a_second_default() -> None:
    """同一个事实不许有两份：provider 类上不再留 DEFAULT_PARAM_STYLE。"""
    assert not hasattr(DeepSeekLlm, "DEFAULT_PARAM_STYLE")
    assert not hasattr(DeepSeekVision, "DEFAULT_PARAM_STYLE")
