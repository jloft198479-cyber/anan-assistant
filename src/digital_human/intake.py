"""投进来的东西怎么分：谁是当前，其余都当资料。

扁平规则（2026-11-02 用户拍板）：

- 所有能读的文件地位一样，没有格式强弱，也没有"课本 / 资料"的身份；
- 还没有当前时，**按拖入顺序取第一份**当当前；已经有当前时，拖入只加文件、
  不改当前（要换，点标签或打开那份文件）；
- "跟页"是能力，不是身份：能跟页的文件在放映时多一条页码，不能的就没有；
- 没有体量闸：任何文件都能当当前。它整份进不进上下文由漏斗按体量决定，
  跟"身份"无关；唯一的门槛是"能不能读"（打不开的不当当前）。

这里只做判断，不碰界面、不碰磁盘，方便单测。
`materials.scan` 已经把收不下的、空的、损坏的挡在外面并给了人话；
扫描版 PDF 会收下并说明图片识别的边界。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import materials
from .lesson import probe
from .prep import same_file

# 当前是哪来的：正在放映 / 老师点标签定的 / 只是打开着（兜底）
SOURCE_SHOW = "show"
SOURCE_PICKED = "picked"
SOURCE_EDIT = "edit"
SOURCE_NONE = "none"


@dataclass(frozen=True)
class Intake:
    """一次投递的判断结果。"""

    files: tuple[str, ...]        # 收下的全部，按拖入顺序
    rejects: tuple[str, ...]      # 拒收的人话
    main: str | None              # 现在的当前；None 表示没有
    docs: tuple[str, ...]         # 当资料的部分
    notes: tuple[str, ...] = ()   # 打不开的当场交代（通常为空）


def decide(
    paths: list[str] | tuple[str, ...],
    current: str | None = None,
) -> Intake:
    """把这一批收下，并决定"当前"是谁。

    `current` 是老师此刻在用的那份（可能来自打开的文件、点过的标签）。
    有当前就保持不动；没有就按拖入顺序取第一份。
    """
    found, rejects = materials.scan(paths)
    files = tuple(str(path) for path in found)
    if not files:
        return Intake(files=(), rejects=tuple(rejects), main=None, docs=())

    main = current or None
    notes: list[str] = []
    if not main:
        # 第一份有效的就是当前；扫描版有页数，也能当当前按页读图。
        for item in files:
            check = probe(Path(item))
            if check.chars > 0 or check.pages > 0:
                main = item
                break
            notes.append(f"《{Path(item).stem}》打不开，可能加密或损坏，先不用了")
    docs = tuple(
        item for item in files if not (main and same_file(item, main))
    )
    return Intake(
        files=files, rejects=tuple(rejects), main=main, docs=docs, notes=tuple(notes)
    )
