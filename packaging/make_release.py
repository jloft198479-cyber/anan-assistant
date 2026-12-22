r"""打 GitHub Release 用的安装包与更新清单（latest.json）。

跑法：先跑 packaging\build.ps1（已自动调用本脚本），或手动：
    .venv\Scripts\python.exe packaging\make_release.py
产物在 dist\release\：
    anan-assistant-<version>-win64.zip   整包（不含 data/ 用户数据）
    latest.json                          自动更新清单（版本、地址、sha256、大小）
把这两个文件上传到 GitHub Releases 的 v<version> 标签下即可。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
ASSET_TEMPLATE = "anan-assistant-{version}-win64.zip"

sys.path.insert(0, str(ROOT / "src"))
from digital_human import update as update_module
from digital_human.version import __version__


def find_app_dir() -> Path:
    candidates = (
        [p for p in DIST.iterdir() if (p / update_module.EXE_NAME).is_file()]
        if DIST.is_dir() else []
    )
    if not candidates:
        raise SystemExit("dist 里没有成品目录，先跑 packaging\\build.ps1")
    return candidates[0]


def write_zip(app_dir: Path, zip_path: Path) -> tuple[str, int]:
    """把成品目录压成 zip，排除 data/（老师的 Key、设置、缓存绝不进安装包）。"""
    digest = hashlib.sha256()
    size = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(app_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(app_dir)
            if rel.parts and rel.parts[0] == "data":
                continue
            if "__pycache__" in rel.parts or path.suffix == ".pyc":
                continue
            archive.write(path, rel.as_posix())
    with open(zip_path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def make_manifest(version: str, asset_name: str, sha256: str, size: int, notes: str) -> dict:
    url = (
        f"https://github.com/{update_module.UPDATE_REPO}/releases/download/"
        f"v{version}/{asset_name}"
    )
    return {
        "version": version,
        "notes": notes,
        "pub_date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": {
            update_module.PLATFORM: {"url": url, "sha256": sha256, "size": size}
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 GitHub Release 安装包与 latest.json")
    parser.add_argument("--notes", default="", help="更新说明（显示在更新清单里）")
    args = parser.parse_args(argv)
    app_dir = find_app_dir()
    version = __version__
    out_dir = DIST / "release"
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_name = ASSET_TEMPLATE.format(version=version)
    zip_path = out_dir / asset_name
    sha256, size = write_zip(app_dir, zip_path)
    manifest = make_manifest(version, asset_name, sha256, size, args.notes)
    update_module.parse_manifest(manifest)  # 自检：清单格式必须能过更新端校验
    manifest_path = out_dir / "latest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"安装包：{zip_path}")
    print(f"清单：  {manifest_path}")
    print(f"版本：  v{version}  大小：{size / 1048576:.1f} MB")
    print(f"sha256：{sha256}")
    print(f"上传到 GitHub Releases 标签 v{version}：")
    print(
        f'  gh release create v{version} "{zip_path}" "{manifest_path}" '
        f'--title "v{version}" --notes "{args.notes}"'
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
