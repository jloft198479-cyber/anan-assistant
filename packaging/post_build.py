"""打包后把"给人看的文件"放到 exe 旁边。

PyInstaller 6 会把 spec 里的 datas 收进 `_internal`，老师双击 exe 根本看不到，
等于没带。这个脚本在打包后把它们复制到成品根目录，找得到、能直接双击打开。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"

# 源文件在 docs/，复制到成品根目录时只留文件名，老师一眼能找到。
# 「备课资料方案」「数字人最佳方案」两份 2026-11-19 已归档进 docs/archive/，口径过期，
# 不再打包（同 digital-human.spec 的 datas）。
DOCS = ["docs/数字人形象素材标准.md"]
TOOLS = ["check_avatar.py"]
# packaging 里给老师的两份：使用说明，以及启动失败时的兜底入口
PACKAGED = ["使用说明.txt", "启动桌宠.cmd"]


def main() -> None:
    apps = [p for p in DIST.iterdir() if (p / "anan助教.exe").is_file()]
    if not apps:
        raise SystemExit("dist 里没有成品目录，先跑 PyInstaller")
    app = apps[0]

    # 源文件缺了就喊，不许静默跳过：静默跳过 = 成品少几份说明，而打包照样绿，
    # 谁也不知道（2026-11-19 正本重写后这里静默漏了两个月）。
    missing: list[str] = []

    def copy_one(src: Path, dst: Path) -> None:
        if not src.exists():
            missing.append(str(src.relative_to(ROOT)))
            return
        shutil.copy2(src, dst)

    for name in DOCS:
        copy_one(ROOT / name, app / Path(name).name)

    tool_dir = app / "tools"
    tool_dir.mkdir(exist_ok=True)
    for name in TOOLS:
        copy_one(ROOT / "tools" / name, tool_dir / name)

    for name in PACKAGED:
        copy_one(ROOT / "packaging" / name, app / name)

    if missing:
        raise SystemExit("打包收尾缺文件（DOCS/TOOLS/PACKAGED 里有不存在的项）：\n  " + "\n  ".join(missing))

    # 形象定制包：手册 + 生成器。整套目录搬过去，用户拿去自己做形象。
    # 用 dirs_exist_ok 覆盖同名文件而不删目录，不做 rmtree。
    kit = ROOT / "形象定制包"
    if kit.exists():
        shutil.copytree(
            kit,
            app / "形象定制",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

    print(f"给老师的文件已放到 {app}")
    for name in DOCS + PACKAGED:
        print(f"  {Path(name).name}")
    print(f"  tools\\{'  tools\\'.join(TOOLS)}")
    if kit.exists():
        print("  形象定制\\（形象定制手册.md ＋ 形象包生成器\\）")


if __name__ == "__main__":
    main()
