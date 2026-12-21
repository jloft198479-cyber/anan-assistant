"""火山方舟的对话实现：OpenAI 兼容 chat，只做协议里的 `Llm`。

请求、流式解析、超时与错误分类都在 `openai_compat.py`；这里只留自家差异：
地址默认值、错误码表按哪家查、思考开关的参数形态。语音识别/合成/看图未接，
能力声明里不写，装配前就被拦下，不会悄悄借用别家。
"""

from __future__ import annotations

from typing import ClassVar

from ..models import ARK_BASE_URL, LLM
from .openai_compat import OpenAICompatibleLlm


class ArkLlm(OpenAICompatibleLlm):
    SERVICE = "方舟"
    PROVIDER_ID = "ark"
    KIND = LLM

    # 第二张表：方舟内部的两种参数形态。用哪一种由 `models/catalog.py` 里
    # 每个模型的 `param_style` 声明，这里不按模型名前缀做判断。
    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {
        # 豆包系：思考开关是 body 里的 thinking 对象。
        "thinking": {
            "mode": "body_json",
            "body": {"thinking": {"type": "disabled"}},
        },
        # deepseek 系：平铺的 reasoning_effort，none 表示不思考。
        "reasoning_effort": {
            "mode": "flat",
            "key": "reasoning_effort",
            "value": "none",
        },
    }

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = ARK_BASE_URL,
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
