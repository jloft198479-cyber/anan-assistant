"""语音条上方那一行文件标签：这一摊在用哪些文件，一眼看得见。

只有一张账（`session.Session.materials`），标签条和备课框是它的两个视图：
标签条常驻、只显示最要紧的三份；备课框负责逐份移出、看全单（拖进来就自动备课）。

这里只管**算出该显示哪三个、每个写什么字**，不碰窗口也不碰画布——
那一层在 `bar.py`。分开的好处是这一层能单测，而单测不用起窗口。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

MOST = 3        # 一行最多几个标签，多了不上第二行（课上遮挡屏幕）
TAG_CHARS = 5   # 每个标签只留这几个字：完整的名字走悬停气泡


@dataclass(frozen=True)
class Tag:
    """一个标签：点它是"设为课件"，点×是"从这一课里去掉"。"""

    path: str
    label: str      # 3–5 个字，画在条上
    full: str       # 全名，悬停气泡里显示
    is_deck: bool   # 当前课件：高亮


@dataclass(frozen=True)
class TagRow:
    """整行：几个标签 + 藏起来几份。`key()` 一样就不必重画。"""

    tags: tuple[Tag, ...] = ()
    hidden: int = 0     # 还有几份没显示，显示成「+N」

    def key(self) -> tuple:
        return (
            tuple((tag.path, tag.label, tag.is_deck) for tag in self.tags),
            self.hidden,
        )


def label_of(path: str) -> str:
    """条上那几个字：文件名去掉扩展名，最多 5 个。

    只留 5 个字不是为了省地方，是为了让条不变宽——完整名字在悬停气泡里看。
    """
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    return stem[:TAG_CHARS] or suffix_of(path)


def suffix_of(path: str) -> str:
    """扩展名大写。主文件名短得没字可显示、或者跟旁边那枚撞了，就靠它认。"""
    return os.path.splitext(os.path.basename(str(path)))[1].lstrip(".").upper()[:TAG_CHARS] or "文件"


def _labels(taken: list[str]) -> list[str]:
    """同一排里不许出现两个一样的字。

    最常撞的是"同一份课件另存了一份 PDF"（`函数的极限.pptx` 与 `.pdf`）：
    主干都取前 5 个字，画出来一模一样，老师分不清点的是哪份。撞了就让
    后一枚退成扩展名（`PDF`）——三个字以内，一眼分开，也不撑宽条。
    当前课本排第一，所以它永远保住主干。
    """
    used: set[str] = set()
    labels: list[str] = []
    for item in taken:
        text = label_of(item)
        if text in used:
            text = suffix_of(item)
        used.add(text)
        labels.append(text)
    return labels


def row(paths, deck: str | None = None, *, most: int = MOST) -> TagRow:
    """排出这一行。第 1 位固定当前课件，后面按"最近拖进来的"排（后拖的在前）。

    `paths` 用 `session.materials` 的顺序（清单只在内存）：它就是老师拖入的顺序，最后一份最新。
    当前课件即使不在清单里（正在放映的是另一份）也占第一位——课中任何时候
    都要能一眼看出"它现在讲的是哪一份"。
    """
    seen: set[str] = set()
    unique: list[str] = []
    for raw in paths:
        text = str(raw)
        if not text or _key(text) in seen:
            continue
        seen.add(_key(text))
        unique.append(text)

    head: list[str] = []
    if deck:
        head = [deck]
        unique = [item for item in unique if _key(item) != _key(deck)]

    # 后拖的在前：清单是插入顺序，倒着取就是"最近的先"
    tail = list(reversed(unique))
    taken = head + tail[: max(0, most - len(head))]
    taken = taken[:most]
    labels = _labels(taken)
    tags = tuple(
        Tag(path=item, label=label, full=os.path.basename(item),
            is_deck=bool(deck) and _key(item) == _key(deck))
        for item, label in zip(taken, labels)
    )
    return TagRow(tags=tags, hidden=max(0, len(head) + len(tail) - len(tags)))


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))
