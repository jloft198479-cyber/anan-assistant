"""可选音色：照官方音色列表（合成模型那一档）抄下来的。

出处与官网链接记在 `catalog.py` 的平台条目（`voice_list_url`）。
顺序也照原文：社交陪伴（标杆）→ 儿童有声书 → 方言 → 语音助手 → 社交陪伴
→ 有声书 → 短视频配音。改了顺序就等于改了老师在设置里"随手翻到谁"的概率。

`instruct` 记的是官方标注该音色能用指令改什么：目前只有龙安洋（情感）和
龙安欢（九种方言）支持。别的音色传指令会被服务端忽略，别拿它当通用能力。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    trait: str
    age: str
    gender: str
    scene: str
    instruct: str = ""


VOICES: tuple[Voice, ...] = (
    Voice("longanyang", "龙安洋", "阳光大男孩", "20~30", "男声", "社交陪伴", "情感"),
    Voice("longanhuan_v3", "龙安欢", "欢脱元气女", "20~30", "女声", "社交陪伴", "方言"),
    Voice("longshanshan_v3", "龙闪闪", "戏剧化童声", "6~15", "童声", "儿童有声书"),
    Voice("longlaotie_v3", "龙老铁", "东北直率男", "25~30", "男声", "方言（东北话）"),
    Voice("longanyun_v3", "龙安昀", "居家暖男", "30~35", "男声", "语音助手"),
    Voice("longanwen_v3", "龙安温", "优雅知性女", "25~35", "女声", "语音助手"),
    Voice("longanlang_v3", "龙安朗", "清爽利落男", "20~25", "男声", "语音助手"),
    Voice("longhua_v3", "龙华", "元气甜美女", "20~25", "女声", "社交陪伴"),
    Voice("longlaobo_v3", "龙老伯", "沧桑岁月爷", "60 以上", "男声", "有声书"),
    Voice("longlaoyi_v3", "龙老姨", "烟火从容阿姨", "60 以上", "女声", "有声书"),
    Voice("longhouge_v3", "龙猴哥", "经典猴哥", "20~25", "男声", "短视频配音"),
)


def describe(voice: Voice) -> str:
    """设置窗里那行小字。框里已经是"名字 · 特质"，这行只补年龄、场景和能改什么。"""
    age = voice.age if voice.age.endswith("岁") else f"{voice.age} 岁"
    text = f"{voice.gender} · {age} · {voice.scene}"
    if voice.instruct:
        text += f" · 可设{voice.instruct}"
    return text
