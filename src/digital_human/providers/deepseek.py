"""DeepSeek 官方：OpenAI 兼容 chat，接的是"脑子"那两件事——答题 + 看图。

请求、流式解析、超时与错误分类都在 `openai_compat.py`；这里只留自家差异：
地址默认值、错误码按哪家查、思考开关的参数形态。识别/合成没接（它家没有实时
麦克风流那一档），能力声明里不写，装配前就被拦下，不会悄悄借用别家。

2026-11-04 实测（一把真 Key，`.tmp/do/probe_deepseek2.py`）：
- `deepseek-flash` **默认就开思考**，不显式关，可见首字从 0.75 秒变 1.0 秒；
- 看图时不关思考，1200 token 全部花在思考上、可见输出一个字没有，白等 5.8 秒；
- `deepseek-v4-pro` 传了"关思考"仍然出 reasoning，且收图只烧 token 不出字。
所以思考形态声明成一条，两家（答题/看图）共用；看图清单里只放 flash。
"""

from __future__ import annotations

from typing import ClassVar

from ..models import DEEPSEEK_BASE_URL, LLM, VISION
from .openai_compat import OpenAICompatibleLlm, OpenAICompatibleVision

# 一家的形态写一遍就够：关思考往 body 里塞 disabled，开思考补 enabled + 努力档。
_THINKING: dict[str, object] = {
    "mode": "body_json",
    "body": {"thinking": {"type": "disabled"}},
    "when_on": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
}


class DeepSeekLlm(OpenAICompatibleLlm):
    SERVICE = "DeepSeek"
    PROVIDER_ID = "deepseek"
    KIND = LLM

    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {"thinking": _THINKING}

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = DEEPSEEK_BASE_URL,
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


class DeepSeekVision(OpenAICompatibleVision):
    """看图只有一条命：必须关思考。底座按声明拼，这里只登记自家归属。"""

    PROVIDER_ID = "deepseek"
    KIND = VISION
    BASE_URL = DEEPSEEK_BASE_URL

    # 统一开关形态登记在 catalog 的 `param_style_defaults`，这里不留第二份。
    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {"thinking": _THINKING}
