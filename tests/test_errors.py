"""三张声明表：错误码分类、参数形态、报错文案。

只测表本身和 table 的消费方式，不发真实请求、不碰计费接口。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from openai import APIError, APIStatusError

from digital_human import config
from digital_human.providers import ProviderError, build_providers
from digital_human.providers.ark import ArkLlm
from digital_human.providers.errors import classify, error_hint, extract_error


def _status_error(status: int, body: dict) -> APIStatusError:
    request = httpx.Request("POST", "https://example.com/chat/completions")
    response = httpx.Response(status, request=request, json=body)
    return APIStatusError("boom", response=response, body=body)


def _settings(**kwargs):
    base = {
        "brain_platform": "ark",
        "voice_platform": "ark",
        "api_key": "test-key",
        "provider_keys": {"ark": "ark-test", "dashscope": "sk-test"},
        "mock": False,
    }
    base.update(kwargs)
    return config.Settings(**base)


# ---------- 第一张表：错误码 → 类别 ----------


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (401, "AuthenticationError", "auth"),
        (403, "AccountOverdueError", "overdue"),
        (403, "AccessDenied", "auth"),
        (403, "OperationDenied.PermissionDenied", "auth"),
        (403, "OperationDenied.ServiceNotOpen", "not_opened"),
        (403, "InvalidSubscription", "not_opened"),
        (429, "QuotaExceeded", "quota"),
        (429, "SetLimitExceeded", "quota"),
        (429, "RequestBurstTooFast", "rate_limited"),
        (429, "RateLimitExceeded.EndpointRPMExceeded", "rate_limited"),
        (429, "ServerOverloaded", "rate_limited"),
        (429, "ModelLoadingError", "rate_limited"),
    ],
)
def test_ark_codes_land_in_their_own_bucket(status: int, code: str, kind: str) -> None:
    """方舟的码逐条来自官方文档：欠费、未开通、无权限、额度、限流各是各的。"""
    info = classify(status, {"error": {"code": code, "message": "x"}}, "ark")
    assert info.kind == kind


def test_ark_429_is_split_by_code_not_by_status() -> None:
    """同样是 429：额度用完不可重试，限流可重试，不能合成一类。"""
    quota = classify(429, {"error": {"code": "QuotaExceeded"}}, "ark")
    burst = classify(429, {"error": {"code": "RequestBurstTooFast"}}, "ark")
    assert quota.kind == "quota"
    assert burst.kind == "rate_limited"


def test_dashscope_free_tier_code_stays_with_dashscope() -> None:
    """FreeTierOnly 是百炼的口径，方舟没有；它只该在 dashscope 那段命中。"""
    body = {"error": {"code": "AllocationQuota.FreeTierOnly", "message": "Free quota exhausted."}}
    assert classify(403, body, "dashscope").kind == "quota"
    # 方舟不认这个码 → 落到 403 兜底 auth（方舟的 403 额度用完另有 AccountOverdueError）。
    assert classify(403, body, "ark").kind == "auth"


def test_status_fallback_when_code_is_unknown() -> None:
    assert classify(401, {}, "ark").kind == "auth"
    assert classify(404, {}, "ark").kind == "not_opened"
    assert classify(429, {}, "ark").kind == "rate_limited"
    assert classify(418, {}, "ark").kind == "unknown"


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_is_the_vendors_fault_not_the_teachers_network(status: int) -> None:
    """服务端 5xx 归「服务商暂时故障」，不再叫老师去检查网络（审查问题 27）。"""
    info = classify(status, {}, "ark")
    assert info.kind == "server"
    hint = error_hint(info.kind, "豆包")
    assert "服务商" in hint
    assert "检查网络" not in hint


def test_client_does_not_hide_a_second_attempt_behind_the_timeout() -> None:
    """SDK 不再自带重试：单次超时就是最坏等待，不会翻倍（审查问题 28）。"""
    llm = ArkLlm(api_key="ark-test", model="doubao-seed-2-1-pro-260915")
    assert llm._client.max_retries == 0


# ---------- 形状容错：错误体摆法不一 ----------


@pytest.mark.parametrize(
    ("body", "code", "message"),
    [
        ({"error": {"code": "X", "message": "M"}}, "X", "M"),
        ({"msg": "M", "code": "X"}, "X", "M"),
        ({"error_msg": "M", "code": "X"}, "X", "M"),
        ({"header": {"message": "M"}}, "", "M"),
        ({"response": {"error": {"message": "M"}}}, "", "M"),
        ('{"err": {"code": "X", "message": "M"}}', "X", "M"),
    ],
)
def test_extract_error_is_shape_tolerant(body: object, code: str, message: str) -> None:
    """one-api 那七种摆法都认：取到码或说明就算成功，原始片段留空。"""
    got_code, got_message, raw = extract_error(body)
    assert (got_code, got_message, raw) == (code, message, "")


def test_plain_text_error_becomes_a_raw_snippet() -> None:
    """连 JSON 都不是的原文，也要原样交出来给提示里的"错误片段"。"""
    code, message, raw = extract_error("plain text error")
    assert (code, message) == ("", "")
    assert raw == "plain text error"


def test_unknown_body_keeps_a_raw_snippet() -> None:
    _, message, raw = extract_error({"weird": ["nested"]})
    assert message == ""
    assert "weird" in raw
    assert len(raw) <= 200


def test_classify_carries_the_message_for_the_hint() -> None:
    info = classify(429, {"error": {"code": "QuotaExceeded", "message": "quota exhausted"}}, "ark")
    assert info.kind == "quota"
    assert info.message == "quota exhausted"


# ---------- 第三张表：类别 → 文案 ----------


def test_rate_limited_is_retryable_but_quota_is_not() -> None:
    retry = error_hint("rate_limited", "测试平台")
    quota = error_hint("quota", "测试平台")
    assert "可重试" in retry
    assert "重试无用" in quota
    assert retry != quota


def test_platform_name_comes_from_the_caller_not_the_table() -> None:
    assert "测试平台" in error_hint("quota", "测试平台")
    assert "测试平台" not in error_hint("quota", "")


# ---------- 第二张表：参数形态 ----------


def test_ark_deepseek_model_gets_reasoning_effort_off() -> None:
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-1-flash-261017")
    body = llm._extra_body()
    assert body == {"reasoning_effort": "none"}
    assert "thinking" not in body


def test_ark_doubao_model_gets_thinking_disabled() -> None:
    llm = ArkLlm(api_key="ark-test", model="doubao-seed-2-1-pro-260915")
    body = llm._extra_body()
    assert body == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in body


class _EmptyStream:
    def __aiter__(self) -> _EmptyStream:
        return self

    async def __anext__(self) -> object:
        raise StopAsyncIteration


def test_request_body_really_carries_the_declared_switch(monkeypatch) -> None:
    """不只看 `_extra_body()`：真的发出去的请求里也得是那个字段。"""
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _EmptyStream()

    for model, expected in (
        ("deepseek-v4-1-flash-261017", {"reasoning_effort": "none"}),
        ("doubao-seed-2-1-pro-260915", {"thinking": {"type": "disabled"}}),
    ):
        llm = ArkLlm(api_key="ark-test", model=model)
        captured.clear()
        monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
        asyncio.run(_drain(llm))
        assert captured["extra_body"] == expected


def test_passthrough_bag_is_always_merged_in() -> None:
    """`chat_template_kwargs` 这类与思考无关的参数，声明在 passthrough 里每次都带。"""
    from digital_human.providers.openai_compat import thinking_params

    style = {
        "mode": "body_json",
        "body": {"thinking": {"type": "disabled"}},
        "passthrough": {"chat_template_kwargs": {"enable_thinking": False}},
    }
    assert thinking_params(style, thinking=False) == {
        "chat_template_kwargs": {"enable_thinking": False},
        "thinking": {"type": "disabled"},
    }
    assert thinking_params(style, thinking=True) == {
        "chat_template_kwargs": {"enable_thinking": False}
    }


def test_undeclared_model_gets_no_extra_parameters() -> None:
    """没在 catalog 里声明形态的模型一个参数都不发，免得 400 未知参数。"""
    assert ArkLlm(api_key="ark-test", model="glm-5-3-flash-260828")._extra_body() is None
    assert ArkLlm(api_key="ark-test", model="某家模型")._extra_body() is None


def test_deep_mode_turns_thinking_on_for_ark() -> None:
    """深度档的开关要真的传下去（上一轮算出来却没传）。"""
    _, llm, _ = build_providers(_settings(answer_style="deep"))
    assert isinstance(llm, ArkLlm)
    assert llm._thinking is True
    # 开思考走服务端默认：不再发"关掉"的字段。
    assert llm._extra_body() is None


def test_fast_mode_keeps_thinking_off() -> None:
    assert build_providers(_settings())[1]._thinking is False


# ---------- 流式与开头共用同一张表 ----------


class _BoomStream:
    def __init__(self, body: dict) -> None:
        self._body = body

    def __aiter__(self) -> _BoomStream:
        return self

    async def __anext__(self) -> object:
        raise APIError("mid-stream failure", request=None, body=self._body)


async def _drain(llm: ArkLlm) -> list[str]:
    return [text async for text in llm.stream([{"role": "user", "content": "hi"}])]


def test_stream_error_block_uses_the_same_message_as_a_status_error(monkeypatch) -> None:
    """SSE 中途的 error 块（SDK 抛 APIError）不能冒成"未知异常"，文案要和开头一致。"""
    body = {"error": {"code": "QuotaExceeded", "message": "quota exhausted"}}
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")

    async def fake_create(**kwargs):
        return _BoomStream(body)

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(_drain(llm))

    assert caught.value.kind == "quota"
    assert str(caught.value) == str(llm._status_error(_status_error(429, body)))


def test_stream_error_without_code_keeps_the_detail_snippet(monkeypatch) -> None:
    body = {"error": "gateway exploded"}
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")

    async def fake_create(**kwargs):
        return _BoomStream(body)

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(_drain(llm))

    assert caught.value.kind == "unknown"
    assert "gateway exploded" in str(caught.value)


def test_error_body_shape_survives_json_string(monkeypatch) -> None:
    """流式时 body 可能是一段 JSON 字符串（SSE 的 data 块），也要能认出码。"""
    info = classify(None, json.dumps({"error": {"code": "RequestBurstTooFast"}}), "ark")
    assert info.kind == "rate_limited"


def test_402_is_balance_only_where_that_vendor_documents_it() -> None:
    """状态码兜底也要按家精确：402 是 DeepSeek 文档写明的"余额不足"，
    百炼和方舟没记过这个语义，就不许跨家借（借了会把"别的原因"说成去充值）。"""
    assert classify(402, {"error": {"message": "Insufficient Balance"}}, "deepseek").kind == "overdue"
    assert classify(402, {"error": {"message": "Insufficient Balance"}}, "ark").kind == "unknown"
    assert classify(402, {}, "dashscope").kind == "unknown"


def test_a_quota_sentence_does_not_move_the_bucket() -> None:
    """分类不靠文案关键词：同样的 429，句子写着"额度用完"也仍按限流报（可重试）。
    要改判得靠那家错误码文档里的精确码或精确状态，不靠猜。"""
    info = classify(
        429,
        {"error": {"code": "Throttling.RateQuota", "message": "You exceeded your current quota"}},
        "dashscope",
    )
    assert info.kind == "rate_limited"
    assert "等几秒" in error_hint(info.kind, "阿里云百炼")


# ---------- 受控一次重试：只在一字未吐、失败很快、可重试类别时 ----------


def test_a_fast_transient_error_is_retried_once_before_any_text(monkeypatch) -> None:
    """第一次 503 在吐字前很快就回来了：再试一次，老师看不出断过。"""
    from types import SimpleNamespace

    import digital_human.providers.openai_compat as compat

    monkeypatch.setattr(compat, "RETRY_DELAY_S", 0.0)
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")
    calls: list[int] = []

    class _Once:
        def __init__(self) -> None:
            self.n = 0

        def __aiter__(self) -> _Once:
            return self

        async def __anext__(self):
            if self.n == 0:
                self.n += 1
                choice = SimpleNamespace(
                    delta=SimpleNamespace(content="你好。"), finish_reason="stop"
                )
                return SimpleNamespace(choices=[choice])
            raise StopAsyncIteration

    async def fake_create(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise _status_error(503, {"error": {"message": "busy"}})
        return _Once()

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    assert asyncio.run(_drain(llm)) == ["你好。"]
    assert len(calls) == 2


def test_rate_limited_retry_stops_after_one_more_attempt(monkeypatch) -> None:
    """一直被限流：最多再试一次就放弃，不无限重试。"""
    import digital_human.providers.openai_compat as compat

    monkeypatch.setattr(compat, "RETRY_DELAY_S", 0.0)
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")
    calls: list[int] = []

    async def fake_create(**kwargs):
        calls.append(1)
        raise _status_error(429, {"error": {"message": "slow down"}})

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(_drain(llm))
    assert caught.value.kind == "rate_limited"
    assert len(calls) == 2


def test_a_timeout_is_not_retried(monkeypatch) -> None:
    """超时已经等了很久：再试一次就是翻倍等待（审查问题 28 防回归）。"""
    from openai import APITimeoutError

    import digital_human.providers.openai_compat as compat

    monkeypatch.setattr(compat, "RETRY_DELAY_S", 0.0)
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")
    calls: list[int] = []

    async def fake_create(**kwargs):
        calls.append(1)
        raise APITimeoutError(request=httpx.Request("POST", "https://example.com"))

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(_drain(llm))
    assert caught.value.kind == "timeout"
    assert len(calls) == 1


def test_error_after_text_has_started_is_not_retried(monkeypatch) -> None:
    """已经吐了半句再断：重试会把前半句念两遍，绝不重试。"""
    import digital_human.providers.openai_compat as compat

    monkeypatch.setattr(compat, "RETRY_DELAY_S", 0.0)
    llm = ArkLlm(api_key="ark-test", model="deepseek-v4-flash-ga-260731")
    calls: list[int] = []

    class _HalfThenBoom:
        def __init__(self) -> None:
            self.n = 0

        def __aiter__(self) -> _HalfThenBoom:
            return self

        async def __anext__(self):
            from types import SimpleNamespace

            if self.n == 0:
                self.n += 1
                choice = SimpleNamespace(
                    delta=SimpleNamespace(content="前半句，"), finish_reason=None
                )
                return SimpleNamespace(choices=[choice])
            raise APIError("mid-stream failure", request=None, body={"error": "boom"})

    async def fake_create(**kwargs):
        calls.append(1)
        return _HalfThenBoom()

    monkeypatch.setattr(llm._client.chat.completions, "create", fake_create)
    got: list[str] = []

    async def collect() -> None:
        async for text in llm.stream([{"role": "user", "content": "hi"}]):
            got.append(text)

    with pytest.raises(ProviderError):
        asyncio.run(collect())
    assert got == ["前半句，"]
    assert len(calls) == 1
