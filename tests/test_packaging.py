"""打包脚本的出厂收尾：发出去的 dist 不许带明文 Key（D6）；说明文件路径不许指向已归档的文档。"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_post_build():
    spec = importlib.util.spec_from_file_location(
        "post_build", ROOT / "packaging" / "post_build.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_spec_data_paths_all_exist() -> None:
    """spec 里每个 `str(ROOT / ...)` 都得真在仓库里。

    2026-11-19 正本重写把《备课资料方案》《数字人最佳方案》挪进了 `docs/archive/`，
    spec 的 datas 没跟着改；门禁五项一项都不跑打包，于是这条断裂一直没红。
    补这把锁之后，下次再有文档搬家而 spec 没动，单测当场报错。
    """
    text = (ROOT / "packaging" / "digital-human.spec").read_text(
        encoding="utf-8", errors="replace"
    )
    found = re.findall(r'str\(ROOT\s*/\s*"([^"]+)"(?:\s*/\s*"([^"]+)")?\)', text)
    assert found, "spec 里没找到任何 str(ROOT / ...) 路径，解析规则要跟着改"
    missing = [
        "/".join(part for part in pair if part)
        for pair in found
        if not ROOT.joinpath(*[part for part in pair if part]).exists()
    ]
    assert not missing, f"spec 引用了不存在的路径：{missing}"


def test_post_build_lists_all_exist() -> None:
    """要搬到成品根目录的那几张清单，源文件同样一个都不许缺。"""
    module = _load_post_build()
    wanted = (
        [ROOT / name for name in module.DOCS]
        + [ROOT / "tools" / name for name in module.TOOLS]
        + [ROOT / "packaging" / name for name in module.PACKAGED]
    )
    assert wanted
    missing = [str(path.relative_to(ROOT)) for path in wanted if not path.exists()]
    assert not missing, f"post_build 清单里有不存在的文件：{missing}"


def test_runtime_version_matches_pyproject() -> None:
    """版本号两处必须一致：`pyproject.toml` 的发行版本 ↔ 运行时报出来的那个。

    它们本来就是手写副本（hatch 版本机制不走 pyinstaller，所以没做单源），
    最容易「改一处忘另一处」。右键「关于」现在会显示 `version.__version__`，
    不一致时老师看到的版本就和发出去的包不同，所以锁住。
    """
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from digital_human import version as runtime_version
    finally:
        sys.path.pop(0)
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "pyproject.toml 里找不到 version"
    assert runtime_version.__version__ == match.group(1), (
        f"版本号不一致：version.py={runtime_version.__version__}，"
        f"pyproject.toml={match.group(1)}"
    )


def test_build_script_scrubs_the_key_after_restoring_user_data() -> None:
    """打包最后一步得跑清理脚本，查不过还要拦下这次打包（D6）。

    `scrub_dist.py` 自己测得再细也锁不住"谁调用它"：`build.ps1` 里把这步删掉，
    成品照样带着老师的 Key 发出去。
    """
    script = (ROOT / "packaging" / "build.ps1").read_text(
        encoding="utf-8", errors="replace"
    )
    assert (ROOT / "packaging" / "scrub_dist.py").is_file()

    # 注释里也会提到这个脚本名，所以取最后一次（真正那一行调用）
    call_at = script.rindex("scrub_dist.py")
    # 必须排在"把 data 搬回 dist"之后——搬回正是把 Key 一起带回来的那一步
    assert call_at > script.index("$hadData")

    tail = script[call_at:]
    assert "$LASTEXITCODE" in tail, "清理失败不能当没发生"
    assert "throw" in tail, "清理不干净必须让这次打包失败"


def test_build_script_makes_release_artifacts_after_scrubbing() -> None:
    """自动更新要的 zip 与 latest.json：必须在清 Key 之后生成，且生成失败要拦下打包。"""
    script = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8", errors="replace")
    assert (ROOT / "packaging" / "make_release.py").is_file()
    assert "make_release.py" in script
    assert script.rindex("make_release.py") > script.rindex("scrub_dist.py")
    assert "Release packaging failed" in script


def test_ci_workflow_refuses_same_tag_overwrite_by_default() -> None:
    """CI 默认不许把同号 Release 资产直接覆盖：只有显式 allow_overwrite=true 才走 --clobber。"""
    workflow = (ROOT / ".github" / "workflows" / "build-windows.yml").read_text(
        encoding="utf-8"
    )
    assert "allow_overwrite:" in workflow and "default: false" in workflow
    publish = workflow[workflow.index("      - name: Publish release"):]
    assert "ALLOW_OVERWRITE" in publish and "gh release view" in publish
    clobber_at = publish.index("--clobber")
    guard_at = publish.index("if ($env:ALLOW_OVERWRITE -ne 'true')")
    assert guard_at < clobber_at, "必须先检查显式开关，再执行 --clobber"
