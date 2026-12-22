"""形象包位置：用户目录优先、内置兜底、兜底不许走用户目录。

这几条错了的表现都不是崩溃，而是"导了看不见"或"一直回退到同一个坏包"，
从界面上很难看出来，所以直接测解析结果。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from digital_human.avatar import library


def _make_pack(root: Path, name: str) -> Path:
    pack = root / name
    pack.mkdir(parents=True)
    (pack / "avatar.json").write_text(
        json.dumps({"name": name, "states": {"idle": ["a.webp"]}}), encoding="utf-8",
    )
    return pack


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "data_dir", lambda: tmp_path)
    return tmp_path / "characters"


def test_own_pack_shadows_builtin_with_the_same_folder_name(user_dir) -> None:
    own = _make_pack(user_dir, "anan")
    assert library.avatar_dir("anan") == own
    # 兜底必须绕开用户目录，否则同名坏包会让每次启动都回退到它
    assert library.avatar_dir("anan", builtin_only=True) != own
    assert library.avatar_dir("anan", builtin_only=True).name == "anan"


def test_choices_list_own_packs_first_and_mark_source(user_dir) -> None:
    _make_pack(user_dir, "anan")
    _make_pack(user_dir, "my_marmot")
    rows = library.avatar_choices()

    assert [row[0] for row in rows][:2] == ["anan", "my_marmot"]
    assert rows[1] == ("my_marmot", "my_marmot", library.CUSTOM)
    # 同名只出现一次，且是用户那份
    assert [row[0] for row in rows].count("anan") == 1
    assert rows[0][2] == library.CUSTOM
    assert any(row[0] == "marmot_v2" and row[2] == library.BUILTIN for row in rows)


def test_hidden_scratch_folder_is_not_listed(user_dir) -> None:
    """导入中断留下的 `.import-xxxx` 自带 avatar.json，不能当成一个形象。"""
    _make_pack(user_dir, ".import-abcd")
    _make_pack(user_dir, "my_marmot")

    assert [row[0] for row in library.avatar_choices()][:1] == ["my_marmot"]
    assert ".import-abcd" not in [row[0] for row in library.avatar_choices()]


def test_debug_env_does_not_change_chosen_pack(user_dir, monkeypatch) -> None:
    """DIGITAL_HUMAN_AVATAR 只给桌宠调试用；设置页列表和预览不能被它带跑。"""
    monkeypatch.setenv("DIGITAL_HUMAN_AVATAR", "my_marmot")
    assert library.avatar_dir("anan").name == "anan"


def test_broken_user_pack_falls_back_to_the_builtin_default(tmp_path, monkeypatch) -> None:
    """用户把同名包改坏了：兜底必须绕开用户目录，否则每次启动都回到那个坏包。"""
    from digital_human import config, pet

    monkeypatch.setattr(library, "data_dir", lambda: tmp_path)
    broken = tmp_path / "characters" / config.DEFAULT_AVATAR
    broken.mkdir(parents=True)
    (broken / "avatar.json").write_text("{ 这不是 JSON", encoding="utf-8")
    logged: list[str] = []
    monkeypatch.setattr(pet, "log", logged.append)

    root, pack, note = pet.load_avatar(config.DEFAULT_AVATAR)

    assert root == library.builtin_root() / config.DEFAULT_AVATAR
    assert pack.states["idle"]
    assert "读取失败" in note and config.DEFAULT_AVATAR in note
    assert logged and "读取失败" in logged[0]
