"""检查器自己的绿/红两向：默认拒绝必须真拒，运行时钩子必须真抓到。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("accept_multi", ROOT / "tools" / "accept_multi.py")
assert _spec and _spec.loader
accept = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = accept
_spec.loader.exec_module(accept)

PLATFORMS = ["阿里云百炼", "dashscope", "火山方舟", "ark"]
URLS = [
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://ark.cn-beijing.volces.com/api/v3",
]
MODELS = ["qwen3.6-flash", "deepseek-v4.1-flash-1017", "deepseek-v4-flash-ga-260731"]
DEFAULT_ALLOWED = {"orchestrator", "lesson", "config", "providers.base"}


def _tree(tmp_path: Path) -> tuple[Path, Path]:
    src = tmp_path / "src"
    pkg = src / "digital_human"
    (pkg / "providers").mkdir(parents=True)
    (pkg / "models").mkdir()
    # 网关包：只认 __all__ 里的名字
    (pkg / "providers" / "__init__.py").write_text(
        'from .base import Llm\n__all__ = ["build_providers", "Llm"]\n', encoding="utf-8"
    )
    (pkg / "providers" / "base.py").write_text("class Llm:\n    pass\n", encoding="utf-8")
    (pkg / "providers" / "minimax.py").write_text("class MiniMaxLlm:\n    pass\n", encoding="utf-8")
    (pkg / "models" / "__init__.py").write_text(
        '__all__ = ["resolve_model"]\n', encoding="utf-8"
    )
    (pkg / "models" / "catalog.py").write_text('PLATFORMS = ("sample",)\n', encoding="utf-8")
    return src, pkg


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _scan(src: Path, allowed: set[str] | None = None):
    return accept.scan(
        src,
        platform_names=PLATFORMS,
        platform_urls=URLS,
        model_ids=MODELS,
        allowed=set(DEFAULT_ALLOWED if allowed is None else allowed),
    )


def _checks(reds) -> list[str]:
    return [item.check for item in reds]


# ---------- 白名单本身 ----------


def test_whitelist_entries_all_exist() -> None:
    """白名单不许变成垃圾桶：每一项都得真有其物。"""
    entries = accept.load_whitelist(accept.WHITELIST_FILE)
    assert entries, "白名单不许为空"
    assert len(entries) == len(set(entries)), "白名单有重复行"
    missing: list[str] = []
    for name in entries:
        path = accept.PKG.joinpath(*name.split("."))
        if path.with_suffix(".py").exists() or (path / "__init__.py").exists():
            continue
        if importlib.util.find_spec(name.split(".")[0]) is None:
            missing.append(name)
    assert missing == []


# ---------- 绿样例 ----------


def test_clean_tree_has_no_red_and_no_warn(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(
        pkg / "orchestrator.py",
        "import numpy\n"
        "from .providers import build_providers\n"
        "from .providers.base import Llm\n"
        "from .models import resolve_model\n"
        "def go(settings):\n"
        "    return build_providers(settings)\n",
    )
    reds, warns = _scan(src, {*DEFAULT_ALLOWED, "numpy"})
    assert reds == []
    assert warns == []


def test_models_gateway_allows_public_name(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "lesson.py", "from .models import resolve_model\n")
    reds, _ = _scan(src)
    assert reds == []


def test_chinese_shorthand_is_red(tmp_path: Path) -> None:
    """平台简写和平台全名一样算越界：业务层只说"当前平台"，不认具体名字。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", 'HINT = "去百炼控制台充值"\n')
    reds, warns = _scan(src)
    assert _checks(reds) == ["S2"]
    assert warns == []


def test_ascii_brand_outside_catalog_is_red(tmp_path: Path) -> None:
    """清单外品牌词的兜底：没预先列名单，写 MiniMax 也得红。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "voice.py", "# 以后也许接 MiniMax\nX = 1\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S2"]
    assert "MiniMax" in reds[0].reason


def test_system_vocabulary_is_not_a_brand(tmp_path: Path) -> None:
    """PowerPoint/Word 这类系统词不算品牌，不然每句备注都得踩雷。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "pet.py", "# PowerPoint 放映时别抢焦点\nX = 1\n")
    reds, _ = _scan(src)
    assert reds == []


# ---------- 默认拒绝：三类实证 ----------


def test_brand_new_business_module_is_red(tmp_path: Path) -> None:
    """名字从没出现过的新文件、新厂商模块：不用预先知道，也自动红。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "X = 1\n")
    _write(pkg / "brand_new_feature.py", "from .providers.newcloud import NewCloudLlm\n")
    _write(pkg / "providers" / "newcloud.py", "class NewCloudLlm:\n    pass\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S1"]
    assert reds[0].path.endswith("brand_new_feature.py")


def test_unknown_internal_module_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "from .helper_never_whitelisted import X\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S1"]
    assert "白名单" in reds[0].reason


def test_third_party_outside_whitelist_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "import requests\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S1"]
    assert "白名单外的模块：requests" in reds[0].reason


def test_dunder_import_of_providers_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "__import__('providers')\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S1"]


# ---------- 各种隐身写法 ----------


@pytest.mark.parametrize(
    "body",
    [
        "from . import providers\nX = providers.minimax\n",
        "import importlib\nimportlib.import_module('providers' + '.newcloud')\n",
        "from importlib import import_module as im\nim('providers.newcloud')\n",
        "exec('from .providers.newcloud import NewCloudLlm')\n",
        "import sys\nMOD = sys.modules['digital_human.providers.newcloud']\n",
        "__import__('providers' + '.newcloud')\n",
        "from .providers import *\n",
        "import providers.newcloud\n",
        "from .providers import newcloud\n",
        "from .providers.newcloud import NewCloudLlm\n",
        "from .providers import build_vision\n",
    ],
)
def test_any_vendor_dependency_in_business_is_red(tmp_path: Path, body: str) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", body)
    _write(pkg / "providers" / "newcloud.py", "class NewCloudLlm:\n    pass\n")
    reds, _ = _scan(src)
    assert reds, f"这种写法漏了：{body!r}"
    assert _checks(reds) == ["S1"]
    assert reds[0].path.endswith("orchestrator.py")


@pytest.mark.parametrize(
    "body",
    [
        "import importlib\nimportlib.import_module('digital_human.orchestrator')\n",
        "from importlib import import_module as im\nim('..orchestrator')\n",
        "exec('from ..orchestrator import X')\n",
        "import sys\nsys.modules['digital_human.orchestrator']\n",
    ],
)
def test_providers_dynamic_reverse_import_is_red(tmp_path: Path, body: str) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "X = 1\n")
    _write(pkg / "providers" / "minimax.py", body)
    reds, _ = _scan(src)
    assert _checks(reds) == ["R1"], f"这种写法漏了：{body!r}"


def test_providers_importing_business_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "orchestrator.py", "X = 1\n")
    _write(pkg / "providers" / "minimax.py", "from ..orchestrator import X\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["R1"]


def test_config_is_shared_not_business(tmp_path: Path) -> None:
    """共享底座（配置、音频缓冲）不算业务层，providers 读它不该报红。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "config.py", "X = 1\n")
    _write(pkg / "audio.py", "Y = 1\n")
    _write(
        pkg / "providers" / "minimax.py",
        "from ..config import X\nfrom ..audio import Y\nPAYLOAD = {'task_group': 'audio'}\n",
    )
    reds, _ = _scan(src, {*DEFAULT_ALLOWED, "audio"})
    assert reds == []


# ---------- S4：只看代码，不看说明 ----------


def test_model_literal_in_docstring_or_comment_is_skipped(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(
        pkg / "voices.py",
        '"""音色清单：默认 cosyvoice-v3-flash。"""\n'
        "# 注释里也提一句 qwen3.6-flash\n"
        "X = 1\n",
    )
    reds, _ = _scan(src)
    assert reds == []


def test_model_literal_in_code_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "lesson.py", 'DEFAULT = "qwen3.6-flash"\n')
    reds, _ = _scan(src)
    # 业务层写型号犯 S3；型号出 catalog 犯 S4，两条都该亮。
    assert set(_checks(reds)) == {"S3", "S4"}
    assert reds[0].line == 1


def test_platform_name_in_business_is_red(tmp_path: Path) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "voice.py", "# 这里以前写死了阿里云百炼\n")
    reds, _ = _scan(src)
    assert _checks(reds) == ["S2"]


# ---------- S5：厂商域名与小写厂商词 ----------


def _scan_s5(src: Path, *, domains: list[str] | None = None, words: list[str] | None = None):
    return accept.scan(
        src,
        platform_names=PLATFORMS,
        platform_urls=URLS,
        model_ids=MODELS,
        allowed=set(DEFAULT_ALLOWED),
        vendor_domains=domains or [],
        vendor_words=words or [],
    )


def test_lowercase_vendor_word_is_red(tmp_path: Path) -> None:
    """全小写的厂商词以前漏网：S2 只认"首字母大写 + 内部大写"。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "main.py", "# 调 aliyun 的接口\nX = 1\n")
    reds, _ = _scan_s5(src, words=["aliyun"])
    assert _checks(reds) == ["S5"]
    assert "aliyun" in reds[0].reason


def test_vendor_domain_in_business_is_red(tmp_path: Path) -> None:
    """业务层不许自己写控制台地址：地址一律从 catalog 取。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "main.py", 'CONSOLES = {"bailian": "https://bailian.console.aliyun.com/"}\n')
    reds, _ = _scan_s5(src, domains=["aliyun.com"])
    assert _checks(reds) == ["S5"]
    assert "aliyun.com" in reds[0].reason


def test_plain_words_are_not_vendor(tmp_path: Path) -> None:
    """普通技术词与示例域名不能误报，不然这条断言天天喊狼来了。"""
    src, pkg = _tree(tmp_path)
    _write(pkg / "main.py", '# 调 api 的接口，示例见 https://example.com/docs\nX = 1\n')
    reds, _ = _scan_s5(src, domains=["aliyun.com"], words=["aliyun"])
    assert reds == []


# ---------- 真仓库基线 ----------


def test_real_tree_baseline_is_exact() -> None:
    """真仓库当前应当 0 红：平台名/简写/厂商域名都已清，S3/S4 型号没跑出 catalog，R1 无反向依赖。"""
    allowed = set(accept.load_whitelist(accept.WHITELIST_FILE))
    names, urls, ids, domains, words = accept._catalog_data(accept.SRC)
    reds, _warns = accept.scan(
        accept.SRC,
        platform_names=names,
        platform_urls=urls,
        model_ids=ids,
        allowed=allowed,
        vendor_domains=domains,
        vendor_words=words,
    )
    assert reds == []


# ---------- 退出码 ----------


def test_missing_flag_returns_usage_error() -> None:
    assert accept.main([]) == 2


def test_syntax_error_returns_two(tmp_path: Path, monkeypatch) -> None:
    src, pkg = _tree(tmp_path)
    _write(pkg / "broken.py", "def f(:\n")
    monkeypatch.setattr(accept, "_catalog_data", lambda _src: ([], [], [], [], []))
    assert accept.main(["--check-only"], src=src) == 2


def test_missing_whitelist_returns_two(tmp_path: Path, monkeypatch) -> None:
    src, _pkg = _tree(tmp_path)
    monkeypatch.setattr(accept, "WHITELIST_FILE", tmp_path / "nope.txt")
    monkeypatch.setattr(accept, "_catalog_data", lambda _src: ([], [], [], [], []))
    assert accept.main(["--check-only"], src=src) == 2


# ---------- B：运行时钩子 ----------

HOOK_SCRIPT = """
import asyncio
import json
import os
import sys

src, bad_dir, mode, out = sys.argv[1:5]
sys.path.insert(0, src)
if bad_dir:
    sys.path.insert(0, bad_dir)

records = []

def _importer(frame):
    while frame is not None:
        candidate = frame.f_globals.get("__file__") or ""
        if candidate.endswith(".py"):
            path = candidate.replace(os.sep, "/")
            if "/digital_human/" in path or "/bad/" in path:
                return path
        frame = frame.f_back
    return ""

def _audit(event, args):
    if event != "import":
        return
    try:
        frame = sys._getframe(1)
    except ValueError:
        frame = None
    records.append([_importer(frame), args[0]])

sys.addaudithook(_audit)

from digital_human.config import Settings
from digital_human.providers import build_providers

if mode == "sabotage":
    import bad_business

build_providers(Settings(api_key="test-key"))

from digital_human.lesson import ChunkRecord, Lesson, SlideRecord
from digital_human.orchestrator import Orchestrator
from digital_human.providers.mock import MockAsr, MockLlm, MockTts

lesson = Lesson(
    lesson_id="hook", title="极限", root=".", pdf_path=None, mode="text",
    slides=[SlideRecord(index=1, title="极限", text="极限的直观定义。")],
    chunks=[ChunkRecord(id=1, page=1, source="主课件第 1 张", text="极限的直观定义。",
                        heading="极限", file="课件.pptx")],
    sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
)
orchestrator = Orchestrator(
    lesson, Settings(mock=True), asr=MockAsr(), llm=MockLlm(char_delay_s=0),
    tts=MockTts(16000), emit=lambda event: None,
)
asyncio.run(orchestrator.ask("这页讲什么", 1))

with open(out, "w", encoding="utf-8") as handle:
    json.dump(records, handle, ensure_ascii=False)
"""


def _run_hook(tmp_path: Path, mode: str, bad_dir: str = "") -> list[list[str]]:
    out = tmp_path / f"records_{mode}.json"
    result = subprocess.run(
        [sys.executable, "-c", HOOK_SCRIPT, str(accept.SRC), bad_dir, mode, str(out)],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(ROOT),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def _violations(records: list[list[str]], business_roots: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for importer, name in records:
        path = importer.replace("\\", "/")
        if "/digital_human/providers/" in path or "/digital_human/models/" in path:
            continue
        if not any(path.startswith(root) for root in business_roots):
            continue
        if not name.startswith("digital_human.providers"):
            continue
        if path.endswith("/config.py"):
            found.append((path, name))
            continue
        if name == "digital_human.providers" or name.startswith("digital_human.providers.base"):
            continue
        found.append((path, name))
    return found


def test_runtime_hook_sees_nothing_in_clean_chain(tmp_path: Path) -> None:
    """完整离线问答链路跑一遍：业务层没直接碰厂商子模块，钩子也确实在工作。"""
    records = _run_hook(tmp_path, "clean")
    business = [str(accept.SRC / "digital_human").replace("\\", "/") + "/"]
    assert _violations(records, business) == []
    loaded = {name for _importer, name in records}
    assert "digital_human.providers.aliyun" in loaded, "钩子没抓到工厂加载厂商模块，等于空跑"


def test_runtime_hook_catches_sabotage(tmp_path: Path) -> None:
    """故意让业务文件直接 import 厂商模块：钩子必须抓到。"""
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "bad_business.py").write_text(
        "from digital_human.providers.aliyun import DashScopeVision\n", encoding="utf-8"
    )
    records = _run_hook(tmp_path, "sabotage", str(bad))
    business = [
        str(accept.SRC / "digital_human").replace("\\", "/") + "/",
        str(bad).replace("\\", "/") + "/",
    ]
    found = _violations(records, business)
    assert found, "钩子没抓到直接 import 厂商模块"
    assert all("bad_business.py" in path for path, _name in found)
