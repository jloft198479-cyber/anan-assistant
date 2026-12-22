"""三张声明表里的第一张（错误码）和第三张（文案）。

分类只查表，不做字符串关键词匹配：`(平台, 错误码)` 精确命中，其次 `(平台, 状态码)`
精确命中（同一个数字在不同家意思不同时用它分开），再退到通用状态码兜底，最后落
`unknown`。这样"额度用完"不会因为文案里恰好带 quota 就被误判成 Key 错；接第三家
平台时也只往这几张表里加几行，公共代码不动。

`extract_error` 负责形状容错：各家把错误塞在 `error` / `message` / `msg` /
`err` / `error_msg` / `header.message` / `response.error.message` 里都有，流式时
body 还可能是一段 JSON 字符串。取不到就返回 `unknown`，并带上原始片段供日志/提示。
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass

# 分类结果的取值范围。`timeout` 不在里面：它由超时异常直接给，不来自错误码表。
KINDS: tuple[str, ...] = (
    "quota",
    "overdue",
    "not_opened",
    "auth",
    "rate_limited",
    "server",
    "network",
    "unknown",
)

# ---------- 第一张表：(平台 id, 错误码) → 类别 ----------
#
# 每一条都来自那家自己的错误码文档，不跨家借用：
# 方舟没有 FreeTierOnly / insufficient_quota（那是百炼和 OpenAI 的口径），
# 所以它们只出现在 dashscope 这一段。
ERROR_CODES: dict[tuple[str, str], str] = {
    # 火山方舟（401 / 403 / 429）
    ("ark", "AuthenticationError"): "auth",          # Key 无效 / 账号异常
    ("ark", "InvalidAccountStatus"): "auth",
    ("ark", "AccountOverdueError"): "overdue",       # 账户欠费
    ("ark", "AccessDenied"): "auth",                 # 无权限
    ("ark", "OperationDenied.PermissionDenied"): "auth",
    ("ark", "OperationDenied.ServiceNotOpen"): "not_opened",  # 模型未开通
    ("ark", "InvalidSubscription"): "not_opened",    # 订阅过期
    ("ark", "QuotaExceeded"): "quota",               # 免费额度用完
    ("ark", "SetLimitExceeded"): "quota",            # 安心体验模式上限，服务暂停
    ("ark", "RateLimitExceeded.EndpointRPMExceeded"): "rate_limited",
    ("ark", "RateLimitExceeded.EndpointTPMExceeded"): "rate_limited",
    ("ark", "ModelAccountRpmRateLimitExceeded"): "rate_limited",
    ("ark", "ModelAccountTpmRateLimitExceeded"): "rate_limited",
    ("ark", "ServerOverloaded"): "rate_limited",
    ("ark", "RequestBurstTooFast"): "rate_limited",
    ("ark", "ModelLoadingError"): "rate_limited",
    # 阿里百炼（历史码，只在这一段认）
    ("dashscope", "AllocationQuota.FreeTierOnly"): "quota",
    ("dashscope", "insufficient_quota"): "quota",    # OpenAI 兼容口径
    ("dashscope", "InvalidApiKey"): "auth",
    ("dashscope", "Throttling"): "rate_limited",
    ("dashscope", "Throttling.RateQuota"): "rate_limited",
}

# 状态码兜底：码不在表里（或压根没给码）时按 HTTP 状态猜一个。
# 429 兜底有意落 rate_limited（可重试）；额度用完的 429 由上面的精确码拆出来。
STATUS_FALLBACK: dict[int, str] = {
    401: "auth",
    403: "auth",
    404: "not_opened",
    408: "network",
    429: "rate_limited",
    # 5xx 是服务商那头暂时故障，不是老师网线断了——以前归成 network，文案教人
    # 检查网络，查了也白查（审查问题 27）。
    500: "server",
    502: "server",
    503: "server",
    504: "server",
}

# 按家的精确状态码：同一个数字在不同家意思不同时，在这里分开，不写进全局兜底。
# 402 目前只有 DeepSeek 官方文档写明是"账号余额不足"（它家错误体的 code 恒为
# `invalid_request_error`，401/400/402 长得一样，按码分不开）。百炼和方舟没给过这个
# 语义，所以它们收到 402 落 `unknown`——宁可说"没预料到"，也不把别的原因说成去充值。
# 要往这里加条目，得拿那家的错误码文档原文或实测错误片段，不靠文案关键词猜。
STATUS_BY_PLATFORM: dict[tuple[str, int], str] = {
    ("deepseek", 402): "overdue",
}


@dataclass(frozen=True)
class ErrorInfo:
    """一次错误识别的结论：类别 + 原始码/说明（给日志和"错误片段"用）。"""

    kind: str
    code: str = ""
    message: str = ""
    raw: str = ""


def _json(value: object) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return repr(value)


def _payload(value: object) -> tuple[str, str]:
    """把一个候选值折成 (错误码, 说明)。字符串只当说明，字典两种都取。"""
    if isinstance(value, dict):
        code = str(value.get("code") or value.get("type") or "")
        message = str(value.get("message") or value.get("msg") or "")
        return code, message
    if isinstance(value, str):
        return "", value
    return "", ""


def extract_error(body: object) -> tuple[str, str, str]:
    """从形状未知的错误体里取 (错误码, 说明, 原始片段)。

    依次试 `error` / `err`（字典或字符串）、顶层 `message` / `msg` /
    `error_msg`、`header.message`、`response.error.message`；都取不到就把
    原始内容截一小段放进第三项，交给提示里的"错误片段"。
    """
    data = body
    if isinstance(data, str):
        with contextlib.suppress(ValueError):
            data = json.loads(data)
    if isinstance(data, dict):
        for key in ("error", "err"):
            if key not in data:
                continue
            code, message = _payload(data.get(key))
            code = code or str(data.get("code") or "")
            message = message or str(data.get("message") or "")
            if code or message:
                return code, message, ""
        for key in ("message", "msg", "error_msg"):
            text = data.get(key)
            if text:
                return str(data.get("code") or ""), str(text), ""
        header = data.get("header")
        if isinstance(header, dict) and header.get("message"):
            return str(header.get("code") or ""), str(header["message"]), ""
        response = data.get("response")
        if isinstance(response, dict):
            code, message = _payload(response.get("error"))
            if code or message:
                return code, message, ""
        if data.get("code"):
            return str(data["code"]), str(data.get("message") or ""), ""
    text = body if isinstance(body, str) else _json(body)
    return "", "", text[:200]


def classify(status_code: int | None, body: object, provider_id: str = "") -> ErrorInfo:
    """归一成一个类别：精确 (平台, 码) → 精确 (平台, 状态) → 通用状态兜底 → unknown。"""
    code, message, raw = extract_error(body)
    status = int(status_code or 0)
    kind = ERROR_CODES.get((provider_id, code), "")
    if not kind:
        kind = STATUS_BY_PLATFORM.get((provider_id, status), "")
    if not kind:
        kind = STATUS_FALLBACK.get(status, "unknown")
    return ErrorInfo(kind=kind, code=code, message=message, raw=raw)


# ---------- 第三张表：类别 → (给老师的一句话, 下一步动作) ----------
#
# 平台名从 catalog 取，调用方用 `{platform}` 占位；这里不写任何厂商名。
ERROR_COPY: dict[str, tuple[str, str]] = {
    "quota": (
        "当前模型的额度用完了",
        "去{platform}控制台查看额度或充值；没充值前重试无用",
    ),
    "overdue": (
        "账户欠费，模型服务被停了",
        "去{platform}费用中心充值后，再问一次",
    ),
    "not_opened": (
        "这个模型还没开通",
        "去{platform}控制台激活这个模型，再问一次",
    ),
    "auth": (
        "鉴权失败：Key 无效，或这把 Key 没有该模型的权限",
        "右键「设置…」检查 Key，或去{platform}控制台确认权限",
    ),
    "rate_limited": (
        "问得太快，被服务端限流了",
        "等几秒再问一次——可重试",
    ),
    "server": (
        "服务商那边暂时出故障了，不是你网络的问题",
        "等几秒再问一次；一直这样就稍后再试或换一家平台",
    ),
    "network": (
        "网络断了，连不上服务",
        "检查网络连上后，再问一次",
    ),
    "timeout": (
        "请求超时了",
        "等几秒再问一次",
    ),
    "unknown": (
        "出了点没预料到的问题",
        "再问一次试试；还不行就把下面的错误片段发给技术支持",
    ),
}


def error_hint(
    kind: str,
    platform_name: str = "",
    detail: str = "",
    *,
    prefix: str = "这轮没答上来",
) -> str:
    """查第三张表：把类别翻成老师能听懂的一句话（含下一步做什么）。"""
    known = kind if kind in ERROR_COPY else "unknown"
    head, step = ERROR_COPY[known]
    text = f"{prefix}：{head}。{step.format(platform=platform_name)}。"
    if known == "unknown" and detail:
        text += f"（错误片段：{detail}）"
    return text
