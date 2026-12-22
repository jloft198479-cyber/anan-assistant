"""时机名单：代码常量和标准 §15 的表格必须是同一份。

名单散成好几份是这套东西最容易烂的地方——文档说 20 个、生成器收 20 个、
运行时只认 8 个，用户照着文档画完却被静默退回待机。所以这里逐名字比对。
"""

from __future__ import annotations

from pathlib import Path

from digital_human import sound
from digital_human.avatar import slots

DOC = Path(__file__).resolve().parents[1] / "docs" / "数字人形象素材标准.md"


def _table_names(start: str, end: str) -> list[str]:
    """抽出一节里表格首列的反引号名字（`speaking` ×3 只取 speaking）。"""
    text = DOC.read_text(encoding="utf-8")
    block = text[text.index(start) : text.index(end, text.index(start))]
    names = []
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        first = line.strip("|").split("|")[0]
        if "`" not in first:
            continue
        names.append(first.split("`")[1].strip())
    return names


def test_doc_required_matches_constants() -> None:
    assert _table_names("### 15.1", "### 15.2") == list(slots.REQUIRED)


def test_doc_optional_matches_constants() -> None:
    assert _table_names("### 15.2", "### 15.3") == list(slots.OPTIONAL)


def test_list_is_seventeen_unique_names_with_idle_hard_required() -> None:
    assert len(slots.SLOTS) == 17
    assert len(slots.NAMES) == 17
    assert len(slots.REQUIRED) == 8 and len(slots.OPTIONAL) == 9
    assert all(s.note for s in slots.SLOTS)


def test_sound_names_are_real_slots() -> None:
    """合成音里每个名字都得是一个真时机，否则永远播不到。"""
    assert {s.name for s in slots.SLOTS if s.has_sound} == set(sound.RECIPES)
