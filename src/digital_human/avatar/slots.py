"""公开时机清单：软件按这些名字去形象包里取图。

名字只在这里写一遍。标准 §15 的表格、导入校验、状态音名单都从这里取，
`tests/test_slots.py` 双向比对文档与常量，改了一边另一边会转红。

"必画"不等于"缺了就拒收"：运行时取不到图一律退回 idle（`AvatarPack.group`），
所以只有 idle 是硬要求，其余七个缺了只少演出效果。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..sound import RECIPES


@dataclass(frozen=True)
class Slot:
    name: str
    required: bool
    note: str

    @property
    def has_sound(self) -> bool:
        """包里的 `sounds/<名字>.wav` 会不会被播到。名单以合成音为准。"""
        return self.name in RECIPES


SLOTS: tuple[Slot, ...] = (
    # ---- 必画 8 个 ----
    Slot("idle", True, "待机（呼吸 + 随机眨眼）"),
    Slot("blink", True, "待机时眨眼；说话中只在真停顿（响度归零）眨"),
    Slot("listening", True, "按住话筒在听"),
    Slot("thinking", True, "松手后到开口前"),
    Slot("speaking", True, "说话时嘴三档：闭 / 半开 / 大张（至少 2 张，3 张需 mouth 映射）"),
    Slot("happy", True, "模型打 [鼓励] 标签"),
    Slot("sad", True, "模型打 [提醒] 标签"),
    Slot("drag_hover", True, "拖着文件停在它身上、还没松手"),
    # ---- 可选 9 个 ----
    Slot("take", False, "松手，课件被收下"),
    Slot("working", False, "正在备课"),
    Slot("ready", False, "备课读完"),
    Slot("sorry", False, "出错（含额度用完、课件读不动）"),
    Slot("nod", False, "说完一句收口（0.6 秒）"),
    Slot("confused", False, "没听清"),
    Slot("hello", False, "刚打开（2 秒）"),
    Slot("stretch", False, "90 秒没人理，伸个懒腰"),
    Slot("bye", False, "收到退出（0.7 秒）"),
)

REQUIRED: tuple[str, ...] = tuple(s.name for s in SLOTS if s.required)
OPTIONAL: tuple[str, ...] = tuple(s.name for s in SLOTS if not s.required)
NAMES: frozenset[str] = frozenset(s.name for s in SLOTS)
