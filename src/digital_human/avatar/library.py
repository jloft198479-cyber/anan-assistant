"""形象包在哪、有哪些：用户目录优先，内置兜底。

路径只在这里拼。桌宠加载、设置页列表、设置页预览三处都走这里——各拼一份的
后果是"导入成功，但桌宠还去安装目录找"，用户看到的就是导了没用。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import DEFAULT_AVATAR, data_dir

MANIFEST = "avatar.json"
BUILTIN = "内置"
CUSTOM = "自定义"


def builtin_root() -> Path:
    # main → app → pet → avatar，模块级导入会成环，只能在函数里取
    from ..main import web_dir

    return web_dir() / "assets" / "characters"


def user_root() -> Path:
    return data_dir() / "characters"


def is_portable() -> bool:
    """数据目录是不是跟着软件走。不是的话，导入的形象不会被"整个文件夹拷走"。"""
    from ..config import local_app_data

    try:
        data_dir().relative_to(local_app_data())
    except ValueError:
        return True
    return False


def avatar_dir(name: str | None = None, *, builtin_only: bool = False) -> Path:
    """某个形象的目录。先用户目录、再内置。

    `builtin_only=True` 专供启动兜底：用户同名包坏了时，不能再解析回那个坏包。
    """
    picked = name or DEFAULT_AVATAR
    if not builtin_only:
        own = user_root() / picked
        if own.is_dir():
            return own
    return builtin_root() / picked


def _scan(root: Path, origin: str) -> list[tuple[str, str, str]]:
    """点开头的目录一律不收：导入中断留下的 `.import-xxxx` 不能当成形象。"""
    try:
        folders = sorted(
            path for path in root.iterdir()
            if path.is_dir() and not path.name.startswith(".")
        )
    except OSError:
        return []
    rows = []
    for folder in folders:
        manifest = folder / MANIFEST
        if not manifest.is_file():
            continue
        try:
            name = json.loads(manifest.read_text(encoding="utf-8")).get("name")
        except (OSError, ValueError):
            name = None
        rows.append((folder.name, str(name or folder.name), origin))
    return rows


def avatar_choices() -> list[tuple[str, str, str]]:
    """[(包名, 显示名, 来源)]，自己的排前面；同名时用户包遮住内置包。"""
    found: dict[str, tuple[str, str, str]] = {}
    for row in (*_scan(user_root(), CUSTOM), *_scan(builtin_root(), BUILTIN)):
        found.setdefault(row[0], row)
    return list(found.values()) or [(DEFAULT_AVATAR, DEFAULT_AVATAR, BUILTIN)]


def builtin_choices() -> list[tuple[str, str, str]]:
    """自带形象的清单，导入时查显示名重名用（列表认显示名，光比文件夹名不够）。"""
    return _scan(builtin_root(), BUILTIN)
