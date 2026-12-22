"""设置页接线结构断言：加了 SettingField 却忘了在设置页取值，CI 就红。

对应复查报告里的「设置项两套账」：字段表在 config.SETTING_FIELDS，设置窗的
取值字典是手写的。加一个新字段如果忘了往设置窗的 values 里补，老师改完保存
也不会生效——这条测试把这种漏接提前到 CI。
"""

from __future__ import annotations

import ast
from pathlib import Path

from digital_human import config


def test_every_setting_field_is_collected_by_the_settings_window() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "src" / "digital_human" / "settings_ui.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    collected: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Dict):
            names = [node.target.id] if isinstance(node.target, ast.Name) else []
        else:
            continue
        if "values" not in names:
            continue
        if isinstance(node.value, ast.Dict):
            for key in node.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    collected.add(key.value)
    missing = {field.attr for field in config.SETTING_FIELDS} - collected
    assert not missing, (
        f"这些设置项在设置页没取值（加字段要同步 settings_ui._save 的 values 字典）："
        f"{sorted(missing)}"
    )
    assert "provider_keys" in collected
    assert "api_key" in collected
