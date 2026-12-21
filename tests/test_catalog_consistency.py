"""表与表必须一致：清单写的参数形态名，要在这一家自己的实现里查得到。

这四条不是行为测试，是门禁。行为测试查"发出去的请求形状对不对"（按型号写、只覆盖
测过的型号）；这里查"清单里那个名字到底存不存在于这一家的表里"。拼错或抄成隔壁那格
的合法名字，装配时会查不到形态 → 一个参数都不发 → 不报错、不变慢，只会在课堂上表现成
"看图一个字都不出"。这类静默失效只能靠表与表交叉通查来堵。

真相源是各家 provider 的 `PARAM_STYLES`，不再另建一张"名字全集"：后者回答不了
"这一家有没有实现它"，而且自己会变成第四张需要人手工维护的表。
"""

from __future__ import annotations

from digital_human.models import LLM, VISION, catalog
from digital_human.providers.aliyun import DashScopeLlm
from digital_human.providers.ark import ArkLlm
from digital_human.providers.deepseek import DeepSeekLlm, DeepSeekVision

# 哪家哪类的开关参数由哪个类实现。清单里出现非空形态名的 (平台, 类别) 必须在这儿登记，
# 否则这条门禁会静默放过那张表没覆盖的组合。
STYLE_OWNER = {
    ("dashscope", LLM): DashScopeLlm,
    ("ark", LLM): ArkLlm,
    ("deepseek", LLM): DeepSeekLlm,
    ("deepseek", VISION): DeepSeekVision,
}


def _declared_names() -> list[tuple[str, str, str, str]]:
    """清单声明过的 (平台, 类别, 形态名, 出处)。

    两个来源都要查：型号自己写的 `param_style`，和平台级默认 `param_style_defaults`
    ——后者专门兜"清单外的手填型号名"，拼错同样是一个参数都不发。
    """
    rows: list[tuple[str, str, str, str]] = []
    for info in catalog.PLATFORMS:
        for kind, options in info.models.items():
            for option in options:
                if option.param_style:
                    rows.append((info.id, kind, option.param_style, f"型号 {option.id}"))
        for kind, name in info.param_style_defaults.items():
            rows.append((info.id, kind, name, "平台默认形态"))
    return rows


def test_every_declared_param_style_is_implemented() -> None:
    """清单里每个形态名，都必须在对应 provider 类的 PARAM_STYLES 里。"""
    bad: list[str] = []
    for platform_id, kind, name, origin in _declared_names():
        owner = STYLE_OWNER.get((platform_id, kind))
        if owner is None:
            bad.append(f"{platform_id}/{kind} 的 {name}（{origin}）：对照表里没登记这一家这一类")
        elif name not in owner.PARAM_STYLES:
            bad.append(
                f"{platform_id}/{kind} 的 {name}（{origin}）："
                f"{owner.__name__} 只实现了 {sorted(owner.PARAM_STYLES)}"
            )
    assert not bad, "清单写了这一家没有实现的参数形态，装配时会一个参数都不发：\n" + "\n".join(bad)


def test_style_owner_only_lists_declared_capabilities() -> None:
    """对照表本身不许写错：登记的 (平台, 类别) 必须是那家真声明过的能力。"""
    bad = [
        f"{platform_id}/{kind}"
        for platform_id, kind in STYLE_OWNER
        if kind not in catalog.platform(platform_id).capabilities
    ]
    assert not bad, f"对照表登记了那家没有的能力：{bad}"


def test_every_declared_capability_has_a_model() -> None:
    """声明了能力就必须列得出型号：否则默认型号是空串，客户端会拿空名字去请求。"""
    bad = [
        (info.id, kind)
        for info in catalog.PLATFORMS
        for kind in info.capabilities
        if not catalog.default_model(kind, info.id)
    ]
    assert not bad, f"声明了能力却没列型号：{bad}"
