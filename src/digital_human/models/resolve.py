"""把"配置里存的名字"解析成"真正要用的地址、模型、平台归属"。

配置里只存模型名，解析在这一层统一做：
- 没选 → 该类别的出厂默认；
- 清单里的名字 → 连同它所属的平台，平台自带地址；
- 清单外的名字 → 原样保留，标成"清单外"，地址仍用所选平台的预设。

地址只从 `models/catalog.py` 的内置预设来，不接受手填地址/协议；
providers 和 lesson 只吃这里的结果，不再自己记默认模型名。
"""

from __future__ import annotations

from dataclasses import dataclass

from .catalog import (
    KIND_LABELS,
    ModelOption,
    default_model,
    find,
    platform,
)


@dataclass(frozen=True)
class ModelChoice:
    """一次解析的结论。字段都是"拿来就能用"的，不再需要 Settings。"""

    kind: str
    platform_id: str
    platform_name: str
    # 对话/看图的 HTTP 地址；语音识别与合成走 WebSocket，这里照样填平台地址，
    # 由 provider 决定用不用。
    base_url: str
    model: str
    custom: bool
    option: ModelOption | None

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    def describe(self) -> str:
        """设置页那行小字：清单里就照抄备注，清单外如实说。"""
        if self.option is not None:
            return self.option.describe()
        return f"{self.model} · 清单外的模型名，能不能用取决于平台"


def resolve_model(
    kind: str,
    model: str,
    *,
    platform_id: str = "",
) -> ModelChoice:
    """解析某一类模型。地址只从预设来：老师不填网址、不填协议。"""
    text = (model or "").strip()
    if not text:
        text = default_model(kind, platform_id)

    found = find(kind, text, platform_id)
    if found is not None:
        owner, option = found
        return ModelChoice(
            kind=kind,
            platform_id=owner.id,
            platform_name=owner.name,
            base_url=owner.base_url,
            model=option.id,
            custom=False,
            option=option,
        )

    owner = platform(platform_id)
    return ModelChoice(
        kind=kind,
        platform_id=owner.id,
        platform_name=owner.name,
        base_url=owner.base_url,
        model=text,
        custom=True,
        option=None,
    )
