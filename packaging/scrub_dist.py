"""成品出厂清理：把 Key 从 dist 里抹掉，并断言"dist 不许带非空 Key"。

为什么非有这一步：`build.ps1` 打包前会把 `dist\\<成品>\\data` 挪去 stash、打完原样
搬回，老师的 Key 就跟着搬回了成品。项目规矩是"仅 dist 产出成品软件时才清除 Key"
（AGENTS.md「两条前提」第 3 条），所以清理必须落在"数据已搬回、流程收尾之前"。

Key 在本项目只有一处落盘（`src/digital_human/config.py` 的 load/save）：
  - `provider_keys`：按平台分槽的一本账
  - `api_key`：老存档的单把，现在只是"脑子那家那把"的快捷方式
以后新增 Key 字段，同步加进 SECRET_FIELDS。

用法：
    python packaging/scrub_dist.py           # 清完再查，查不过非零退出（build.ps1 用它）
    python packaging/scrub_dist.py --check   # 只查不动，体检已经躺在 dist 里的包

压缩包只报不清：里面是历史成品，动不动由人决定。
"""

from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
EXE = "anan助教.exe"
SETTINGS = "settings.json"

# settings.json 里装 Key 的字段；审计口径与 config.py 的 load/save 对齐
SECRET_FIELDS = ("provider_keys", "api_key")


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def secret_fields(data: Any) -> list[str]:
    """这份 settings 里还留着哪些非空 Key 字段。只回字段名，不回 Key 本身。"""
    if not isinstance(data, dict):
        return []
    hits = []
    for name in SECRET_FIELDS:
        value = data.get(name)
        if isinstance(value, dict):
            if any(str(v).strip() for v in value.values()):
                hits.append(name)
        elif str(value or "").strip():
            hits.append(name)
    return hits


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def scrub(path: Path) -> None:
    """清成"老师自己点了清除 Key"的样子：文件留着，别的设置一个不动。

    先写临时文件再替换，和 `config.write_settings` 同一套写法。
    """
    data = read_json(path)
    data["provider_keys"] = {}
    data["api_key"] = ""
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def scan(folder: Path) -> list[str]:
    """成品数据目录里还有没有非空 Key。坏文件只有 settings.json 算问题。"""
    problems = []
    for path in sorted((folder / "data").rglob("*.json")):
        try:
            data = read_json(path)
        except (OSError, ValueError):
            # 课件缓存坏掉读不出 Key，不当问题报；Key 只可能落在 settings.json
            if path.name == SETTINGS:
                problems.append(f"{rel(path)} 读不出来，无法确认里面没有 Key")
            continue
        for name in secret_fields(data):
            problems.append(f"{rel(path)}：{name} 还非空")
    return problems


def handle(folder: Path, fix: bool) -> list[str]:
    settings = folder / "data" / SETTINGS
    if not settings.is_file():
        print(f"  {folder.name}：没有 data/{SETTINGS}，天然没有 Key")
        return []
    if fix:
        try:
            data = read_json(settings)
        except (OSError, ValueError):
            pass  # 交给 scan 统一报"读不出来"
        else:
            if isinstance(data, dict) and secret_fields(data):
                scrub(settings)
                print(f"  {folder.name}：已清掉 {rel(settings)} 里的 Key")
            else:
                print(f"  {folder.name}：{SETTINGS} 里本来就没有 Key")
    return scan(folder)


def scan_zip(path: Path) -> list[str]:
    """压缩包只读不修，报出来让人决定：重压一份，或者别再发这个包。"""
    problems = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if Path(name.replace("\\", "/")).name != SETTINGS:
                continue
            try:
                data = json.loads(archive.read(name).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            for field in secret_fields(data):
                problems.append(f"{path.name} 里的 {name}：{field} 还非空")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="清掉 dist 成品里的 Key，并断言没有漏网")
    parser.add_argument("--check", action="store_true", help="只查不动")
    args = parser.parse_args()

    folders = ([p for p in sorted(DIST.iterdir()) if (p / EXE).is_file()]
               if DIST.is_dir() else [])
    if not folders:
        print("dist 里没有成品目录（先跑 PyInstaller）")
        return 0

    problems: list[str] = []
    for folder in folders:
        print(f"成品 {folder.name}{'（只查）' if args.check else ''}")
        problems += handle(folder, fix=not args.check)

    # 历史压缩包不阻断打包，但必须喊出来，否则"发出去的那份"还是带 Key 的
    warnings: list[str] = []
    for path in sorted(DIST.glob("*.zip")):
        warnings += scan_zip(path)

    if problems:
        print("\n检查未通过，这包不能发：")
        for line in problems:
            print(f"  - {line}")
    if warnings:
        print("\n注意（不阻断打包，但别把这个压缩包发出去）：")
        for line in warnings:
            print(f"  - {line}")
    if problems:
        return 1
    print("\n检查通过：dist 成品里没有非空 Key")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
