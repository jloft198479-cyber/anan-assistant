"""OpenAI 兼容接口的公共底座：建客户端、发请求、流式吐字、错误分类。

各家差异只剩三处，用类属性/钩子表达：
- `SERVICE` / `PROVIDER_ID`：出错时怎么称呼自己、错误码表按哪一家查；
- `PARAM_STYLES`：自家思考开关的参数形态，模型在 `models/catalog.py` 里按名字
  声明用哪一种（`_extra_body` 只读声明拼 body，不按模型名前缀写 if/else）；
- `KIND`：本层实现的是哪类服务（用来反查模型的参数声明）。

三个形状各一个类：对话流式吐字（`Llm`）、看图一次性请求（`Vision`）、
按意思找要坐标（`Embed`）。请求形状只在这里写一遍，各家只填类属性。

错误分类与文案都在 `errors.py` 的两张表里，这里只负责把 HTTP/异常喂给它们。
协议在 `base.py`，这一层不新增协议、不碰业务层。
"""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import AsyncIterator, Sequence
from typing import ClassVar

from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI

from ..models import model_param_style
from .base import ProviderError
from .errors import ErrorInfo, classify, error_hint


def _merge(target: dict[str, object], source: dict[str, object]) -> None:
    """把 source 叠进 target；值是字典就继续往下叠，别整块顶掉。"""
    for key, value in source.items():
        current = target.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            _merge(current, value)
        else:
            target[key] = value


def thinking_params(
    style: dict[str, object] | None, *, thinking: bool
) -> dict[str, object]:
    """第二张表的解析器：按一家声明的形态，拼出请求里要带的思考参数。

    - `body_json`：关思考时整块塞进 body（豆包系 `thinking: {type: disabled}`）；
    - `flat`：关思考时把一个键设成声明值（deepseek 系 `reasoning_effort: none`）；
    - `passthrough`：与思考无关、每次都带（`chat_template_kwargs` 这类）；
    - `when_on`：开思考时补的字段；没声明就什么都不发，交给服务端默认。

    没声明形态的模型返回空字典——不认识就不发，免得把不支持的参数怼给人家
    （那会直接 400 InvalidParameter.UnsupportedParameter）。
    """
    if not style:
        return {}
    body: dict[str, object] = dict(style.get("passthrough") or {})
    if thinking:
        _merge(body, dict(style.get("when_on") or {}))
        return body
    mode = str(style.get("mode") or "")
    if mode == "body_json":
        _merge(body, dict(style.get("body") or {}))
    elif mode == "flat" and style.get("key"):
        body[str(style["key"])] = style.get("value")
    return body


# 吐字前的受控重试：只在第一次失败很快（多半是 429/5xx/闪断）时再试一次，
# 已经等过重窗的不再试，也不在吐了字之后重试——总等待不翻倍（复查 P1-4）。
RETRY_WINDOW_S = 4.0
RETRY_DELAY_S = 0.5
RETRYABLE_KINDS = ("rate_limited", "server", "network")


class OpenAICompatibleLlm:
    """实现了 `Llm.stream` 的公共底座。"""

    SERVICE = "对话模型"
    PROVIDER_ID = ""
    KIND = ""
    TEMPERATURE = 0.6
    # 第二张表：本家支持的参数形态名 → 形态声明。子类只填这张表。
    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {}

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str,
        timeout_s: float = 20.0,
        thinking: bool = False,
        param_style: str = "",
    ) -> None:
        self._model = model
        self._thinking = thinking
        # 形态由清单决定：型号声明优先，其次这家的统一形态（`PROVIDER_ID` 就是平台 id）。
        self._param_style = param_style or model_param_style(self.KIND, model, self.PROVIDER_ID)
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_s,
            # 不在 SDK 里偷偷重试：单次超时 20/45 秒再叠一次重试，老师最坏要
            # 等两倍（审查问题 28）。失败就立刻明说，按提示「再问一次」。
            max_retries=0,
        )

    def _extra_body(self) -> dict[str, object] | None:
        params = thinking_params(
            self.PARAM_STYLES.get(self._param_style), thinking=self._thinking
        )
        return params or None

    def _error_for(self, info: ErrorInfo) -> ProviderError:
        detail = info.message or info.raw
        return ProviderError(
            error_hint(info.kind, self.SERVICE, detail), kind=info.kind
        )

    def _status_error(self, exc: APIStatusError) -> ProviderError:
        return self._error_for(classify(exc.status_code, exc.body, self.PROVIDER_ID))

    def _api_error(self, exc: APIError) -> ProviderError:
        """中途（流式）报错没有 HTTP 状态，只有错误体：同样走那两张表。"""
        if isinstance(exc, APIStatusError):
            return self._status_error(exc)
        body = getattr(exc, "body", None) or str(exc)
        return self._error_for(classify(None, body, self.PROVIDER_ID))

    async def stream(
        self, messages: list[dict[str, str]], *, max_tokens: int = 300
    ) -> AsyncIterator[str]:
        self._finish_reason = None
        started = time.monotonic()
        for attempt in range(2):
            yielded = False
            cause: BaseException | None = None
            try:
                response = await self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=self.TEMPERATURE,
                    stream=True,
                    extra_body=self._extra_body(),
                )
                async for chunk in response:
                    if not chunk.choices:
                        continue
                    # 记下模型为什么停：撞到 max_tokens 时是 "length"（即被截断），
                    # 正常结束是 "stop"。拆字数闸后这是唯一能看见"答案被砍半截"的口子，
                    # orchestrator 据此标 truncated，否则永远写死 False、看不见。
                    reason = chunk.choices[0].finish_reason
                    if reason:
                        self._finish_reason = reason
                    text = chunk.choices[0].delta.content
                    if text:
                        yielded = True
                        yield text
                return
            except APITimeoutError as exc:
                err, cause = ProviderError(f"{self.SERVICE}超时，请再问一次", kind="timeout"), exc
            except APIConnectionError as exc:
                err, cause = ProviderError(f"连不上{self.SERVICE}，请检查网络", kind="network"), exc
            except APIStatusError as exc:
                err, cause = self._status_error(exc), exc
            except APIError as exc:
                # 流式途中 SSE 里的 error 块走这里：不补这一条，会冒到上层变成"未知异常"。
                err, cause = self._api_error(exc), exc
            # 只在一字未吐、第一次失败很快、且是可重试类别时再试一次；
            # 吐过字再试会重复念，等过重窗（多半已超时）再试会翻倍等待。
            if (
                yielded
                or attempt >= 1
                or err.kind not in RETRYABLE_KINDS
                or time.monotonic() - started > RETRY_WINDOW_S
            ):
                raise err from cause
            await asyncio.sleep(RETRY_DELAY_S)

    @property
    def finish_reason(self) -> str | None:
        """这一轮为什么停：'stop' 正常说完，'length' 撞到 max_tokens（即被截断）。"""
        return self._finish_reason


class OpenAICompatibleVision:
    """看图的公共底座：整页图片进、整段文字出（一次性请求，不流式）。

    各家差异同 `OpenAICompatibleLlm` 一样只剩三处类属性，请求形状只在这里写一遍。

    看图这一路**永远按"关思考"拼参数**：有的家默认开思考，一旦开起来，token 预算
    全花在思考上、可见输出一个字都没有（2026-11-04 在 DeepSeek 上实测：1200 token
    全是 reasoning、白等 5.8 秒）。所以这里不给 `thinking` 开关，只在 catalog 里
    由每个看图模型声明它该发哪种关法；没声明的一家（百炼）一个多余参数都不发。
    """

    SERVICE = "看图模型"
    PROVIDER_ID = ""
    KIND = ""
    BASE_URL = ""
    TIMEOUT_S = 30.0
    MAX_TOKENS = 1200
    PARAM_STYLES: ClassVar[dict[str, dict[str, object]]] = {}
    PROMPT = (
        "这是课件里的一页。把页面上所有文字按阅读顺序完整抄写，数字和符号别改；"
        "如果有图表、示意图，最后用一两句话说明它画的是什么。"
        "直接输出内容本身，不要开场白，不要解释。"
    )

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = "",
        timeout_s: float | None = None,
        param_style: str = "",
    ) -> None:
        self._model = model
        self._param_style = param_style or model_param_style(self.KIND, model, self.PROVIDER_ID)
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or self.BASE_URL,
            timeout=self.TIMEOUT_S if timeout_s is None else timeout_s,
            # 不在 SDK 里偷偷重试：单次超时 20/45 秒再叠一次重试，老师最坏要
            # 等两倍（审查问题 28）。失败就立刻明说，按提示「再问一次」。
            max_retries=0,
        )

    def _extra_body(self) -> dict[str, object] | None:
        params = thinking_params(self.PARAM_STYLES.get(self._param_style), thinking=False)
        return params or None

    def _hint(self, info: ErrorInfo) -> ProviderError:
        return ProviderError(
            error_hint(
                info.kind, self.SERVICE, info.message or info.raw, prefix="看图失败"
            ),
            kind=info.kind,
        )

    async def read(self, image: bytes, *, mime: str = "image/jpeg") -> str:
        data_url = f"data:{mime};base64," + base64.b64encode(image).decode("ascii")
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": data_url}},
                            {"type": "text", "text": self.PROMPT},
                        ],
                    }
                ],
                max_tokens=self.MAX_TOKENS,
                extra_body=self._extra_body(),
            )
        except APITimeoutError as exc:
            raise self._hint(ErrorInfo(kind="timeout")) from exc
        except APIConnectionError as exc:
            raise self._hint(ErrorInfo(kind="network")) from exc
        except APIStatusError as exc:
            raise self._hint(classify(exc.status_code, exc.body, self.PROVIDER_ID)) from exc
        return (response.choices[0].message.content or "").strip()


class OpenAICompatibleEmbed:
    """按意思找的坐标底座：一段段文字进、一批批向量出（一次性请求，不流式）。

    `/embeddings` 与 chat 同一个 base_url、同一把 Key，请求和响应就是 OpenAI 那套
    形状（百炼官方兼容页，2026-11-05 核），所以直接用 `AsyncOpenAI` 的
    `embeddings.create`，不另写 HTTP。

    一次能收几条各家不一样：`BATCH` 由子类按自家文档填，本层负责切片——
    调用方不该记厂商额度。
    """

    SERVICE = "按意思找"
    PROVIDER_ID = ""
    BASE_URL = ""
    TIMEOUT_S = 30.0
    BATCH: ClassVar[int]

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        base_url: str = "",
        timeout_s: float | None = None,
    ) -> None:
        self._model = model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or self.BASE_URL,
            timeout=self.TIMEOUT_S if timeout_s is None else timeout_s,
            # 不在 SDK 里偷偷重试：单次超时 20/45 秒再叠一次重试，老师最坏要
            # 等两倍（审查问题 28）。失败就立刻明说，按提示「再问一次」。
            max_retries=0,
        )

    def _hint(self, info: ErrorInfo) -> ProviderError:
        return ProviderError(
            error_hint(
                info.kind, self.SERVICE, info.message or info.raw, prefix="按意思找没做成"
            ),
            kind=info.kind,
        )

    async def _batch(self, texts: list[str]) -> list[list[float]]:
        response = await self._client.embeddings.create(model=self._model, input=texts)
        # 服务端不保证按送进去的顺序回，按 index 排一遍再取
        return [
            list(item.embedding) for item in sorted(response.data, key=lambda item: item.index)
        ]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), self.BATCH):
                vectors.extend(await self._batch(list(texts[start:start + self.BATCH])))
        except APITimeoutError as exc:
            raise self._hint(ErrorInfo(kind="timeout")) from exc
        except APIConnectionError as exc:
            raise self._hint(ErrorInfo(kind="network")) from exc
        except APIStatusError as exc:
            raise self._hint(classify(exc.status_code, exc.body, self.PROVIDER_ID)) from exc
        if len(vectors) != len(texts):
            # 少一条就不许拿去比距离：坐标和文字错位，比没有坐标更糟
            raise self._hint(
                ErrorInfo(kind="unknown", message=f"送了 {len(texts)} 条、只回来 {len(vectors)} 条")
            )
        return vectors
