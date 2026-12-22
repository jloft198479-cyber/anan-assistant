"""模型接入的结构断言：默认拒绝，不是“禁止名单”。

只用 `--check-only`：只读扫源码，不联网、不写 `data/`。
退出码：0=全绿，1=有红，2=用错（参数不对/源码读不了/白名单读不了/语法坏掉）。

五条不变量 + 一条反向依赖（对应 docs/多平台接入-规划.md §3.6.2）：

- S1 业务层（`src/digital_human/` 根下所有 .py，排除 `providers/`、`models/`）能 import
  的模块必须在 `tools/business_imports.txt` 白名单里。新出现的模块名天然不在白名单，
  所以自动红——不需要预先知道它叫什么。字符串常量/动态导入解析出的目标名同样查白名单；
  `providers`、`models` 只当“网关包”：只许 `from ... import <__all__ 里的名字>`。
- S2 这些文件不得出现 `catalog.platforms()` 里的平台名/id/地址（精确匹配即红），
  不得出现平台中文简写（如“百炼”），也不得出现清单外的 ASCII 品牌词
  （首字母大写、带内部大写的词；和代码同名的标识符、`NEUTRAL_WORDS` 里的技术词除外）。
- S3 业务层不得出现清单内任一型号 id。
- S4 `src/` 里除 `models/catalog.py` 外，不得出现型号字面量或平台清单定义。
- S5 业务层不得出现厂商域名（`aliyun.com`、`volces.com` 这类）与小写厂商词
  （`aliyun`、`bailian`、`cosyvoice` 这类）：地址与名字一律从 `catalog` 的平台清单取。
  S2 的 ASCII 品牌兜底只认"首字母大写 + 内部大写"，小写写法和塞进代码词汇表的词会漏。
- R1 `providers/`、`models/` 不得反向 import 业务层（静态与动态都查；规划表里的独立依赖检查）。

静态判不了、只能靠运行时钩子兜的写法：`chr()`/编码拼模块名、读文件再 exec、
`getattr(模块, 名字)`、遍历 `sys.modules` 取模块、模块名来自用户输入或配置、
动态 import 后再取属性。
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PKG = SRC / "digital_human"
WHITELIST_FILE = ROOT / "tools" / "business_imports.txt"
VENDOR_SHORTHANDS = ("百炼", "阿里", "通义", "火山", "讯飞", "智谱")
# 清单外的 ASCII 品牌词兜底：首字母大写且带内部大写的词，不在这张技术词表里就算红。
# 这里只收系统 API、控件、字体、项目自有类名，不放任何厂商名。
NEUTRAL_WORDS = frozenset({
    "PowerPoint", "Microsoft", "Windows", "YaHei", "CosyVoice", "OpenAI",
    "Python", "Markdown", "Excel", "Word", "Office",
    "CapsLock", "PySTGMEDIUM", "GpUnit", "UnitPixel", "UnitDisplay",
    "PixelOffsetMode", "PhotoImage", "DoDragDrop", "WindowFromPoint",
    "RegisterHotKey", "CallWindowProc", "DefWindowProc", "CreateWindowEx",
    "AdjustWindowRectExForDpi", "OpenLP", "TrackPopupMenu", "ShellExecute",
    "CtlType", "CtlID", "IiiII", "DigitalHuman", "DigitalHumanAskBox",
    "DigitalHumanCmdPopup", "DigitalHumanInput", "DigitalHumanPet",
    "DigitalHumanAvatarPreview", "BlendOp", "BlendFlags",
    "SourceConstantAlpha", "AlphaFormat", "RegisterClass", "PageUp",
    "PageDown", "PrintScreen", "NumLock", "ScrollLock", "AppData", "GdiplusVersion",
    "DebugEventCallback", "SuppressBackgroundThread", "SuppressExternalCodecs",
})
# 品牌词候选：别粘在代码点号/括号/标识符上，免得把 os.PathLike 之类当品牌。
BRAND_WORD = re.compile(r"(?<![A-Za-z0-9_.])[A-Z][a-z]+[A-Z][A-Za-z]*(?![A-Za-z0-9_.(])")
# S3 里允许 providers/models 依赖的共享底座：配置、音频缓冲这类不掺业务的底层。
# 其余顶层模块一律算业务层，新建文件自动纳入。
SHARED_MODULES = frozenset({"config", "audio", "__init__"})
# 网关包：业务层只能从这里按 __all__ 取名字，不许整包拿走或拿具体子模块。
GATEWAYS = ("providers", "models")
INTERNAL_ROOTS = frozenset({"digital_human", *GATEWAYS})
MODULE_RE = re.compile(r"^\.*[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")

CHECK_TITLES = {
    "S1": "业务层 import 了白名单外的模块",
    "S2": "出现平台名单",
    "S3": "业务层出现清单型号",
    "S4": "型号/默认值/平台清单跑出 catalog",
    "S5": "业务层出现厂商域名/厂商词",
    "R1": "providers/models 反向依赖业务层",
}


@dataclass(frozen=True)
class Finding:
    check: str
    path: str
    line: int
    reason: str

    def render(self) -> str:
        return f"{self.path}:{self.line}  [{self.check}] {self.reason}"


def _display(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _module_parts(path: Path, pkg: Path) -> list[str]:
    rel = path.relative_to(pkg).with_suffix("")
    parts = ["digital_human", *rel.parts]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return parts


def _module_exists(name: str, pkg: Path) -> bool:
    if not name:
        return True
    base = pkg.joinpath(*name.split("."))
    return ((base / "__init__.py").exists()) or base.with_suffix(".py").exists()


def _dunder_all(path: Path) -> set[str]:
    """包公开 API：读 `__all__`；没有这个文件就返回空集（等于全部拒绝）。"""
    if not path.exists():
        return set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") == "__all__" for target in node.targets
        ):
            value = node.value
            if isinstance(value, (ast.List, ast.Tuple)):
                return {
                    item.value
                    for item in value.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
    return set()


# ---------- AST 公共件：静态 import 与一切“字符串指向模块”的写法 ----------


def _resolve_from(node: ast.ImportFrom, package: list[str]) -> tuple[str, list[str]]:
    """`from ... import ...` 的模块全名与被导入名字（保留 `*`）。"""
    if node.level:
        base = package[:]
        drop = node.level - 1
        if drop:
            base = base[: len(base) - drop]
        parts = base + ([node.module] if node.module else [])
    else:
        parts = (node.module or "").split(".") if node.module else []
    if parts and parts[0] == "providers" and len(parts) > 1:
        parts = ["digital_human", *parts]
    return ".".join(parts), [alias.name for alias in node.names]


def _package_of(path: Path, pkg: Path) -> list[str]:
    """相对 import 的基准包：包的 `__init__.py` 就是它自己，普通模块退一级。"""
    parts = _module_parts(path, pkg)
    return parts if path.name == "__init__.py" else parts[:-1]


def _scan_imports(
    path: Path, pkg: Path
) -> tuple[list[tuple[int, str]], list[tuple[int, str, list[str]]]]:
    """返回（import 目标, from 的模块+名字）两类记录。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _package_of(path, pkg)
    imports: list[tuple[int, str]] = []
    froms: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module, names = _resolve_from(node, package)
            froms.append((node.lineno, module, names))
    return imports, froms


def _string_value(node: ast.AST) -> str | None:
    """常量、相邻拼接、f-string 里的常量，一律折成字符串。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_value(node.left)
        right = _string_value(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_string_value(item) for item in node.values if isinstance(item, ast.Constant)]
        return "".join(part for part in parts if part is not None) or None
    return None


def _dynamic_names(tree: ast.AST) -> set[str]:
    """收集动态导入函数的别名：`import_module as im` 也要认得。"""
    names = {"import_module", "__import__", "exec", "eval"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            for alias in node.names:
                if alias.name == "import_module":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "builtins" and alias.asname:
                    names.add(alias.asname)
    return names


def _clean_module_text(text: str) -> str:
    """把 `exec` 里的整句 import 拆成模块部分，去掉引号。"""
    clean = text.strip().strip("'\"")
    if clean.startswith("from "):
        clean = clean[5:].split(" import ")[0]
    elif clean.startswith("import "):
        clean = clean[7:].split(",")[0]
    return clean.strip()


def _module_refs(path: Path) -> list[tuple[int, str]]:
    """所有“字符串指向某个模块”的引用：常量、动态导入、exec、sys.modules。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = _dynamic_names(tree)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    refs: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            # 拼接/调用/f-string 的碎片交给外层统一解析，别拆成两条。
            if isinstance(parents.get(node), (ast.BinOp, ast.Call, ast.JoinedStr)):
                continue
            head = _clean_module_text(node.value).lstrip(".").split(".")[0]
            if head in INTERNAL_ROOTS:
                refs.append((node.lineno, node.value))
        elif isinstance(node, ast.Call):
            func = node.func
            called = getattr(func, "attr", None) or getattr(func, "id", None)
            if called in names and node.args:
                value = _string_value(node.args[0])
                if value:
                    refs.append((node.lineno, value))
            if called == "get" and node.args:
                owner = getattr(func, "value", None)
                if getattr(owner, "attr", "") == "modules":
                    value = _string_value(node.args[0])
                    if value:
                        refs.append((node.lineno, value))
        elif isinstance(node, ast.Subscript):
            if getattr(node.value, "attr", None) == "modules":
                value = _string_value(node.slice)
                if value:
                    refs.append((node.lineno, value))

    unique: list[tuple[int, str]] = []
    for item in refs:
        if item not in unique:
            unique.append(item)
    return unique


def _dyn_target(value: str, package: list[str]) -> list[str] | None:
    """字符串 → 绝对模块名（列表）；认不出模块形状就返回 None。"""
    clean = _clean_module_text(value)
    if not MODULE_RE.match(clean):
        return None
    dots = len(clean) - len(clean.lstrip("."))
    rest = [part for part in clean.lstrip(".").split(".") if part]
    if dots:
        base = package[: len(package) - (dots - 1)]
        return base + rest
    return rest


# ---------- S1：正向白名单 ----------


def _stdlib() -> set[str]:
    return set(sys.stdlib_module_names)


def _verdict(parts: list[str], allowed: set[str], pkg: Path) -> str:
    """空串=合规；否则一句原因。默认拒绝：不认识就是红。"""
    if not parts:
        return "空的模块名"
    if parts[0] == "digital_human":
        parts = parts[1:]
    if not parts:
        return "指向包根，没有具体模块名"
    key = ".".join(parts)
    if _module_exists(key, pkg):
        return "" if key in allowed else f"项目内模块未在白名单：{key}"
    if parts[0] in allowed or parts[0] in _stdlib():
        return ""
    return f"白名单外的模块：{parts[0]}"


def _check_s1(
    files: list[Path], pkg: Path, allowed: set[str], gateway: dict[str, set[str]]
) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        package = _package_of(path, pkg)
        imports, froms = _scan_imports(path, pkg)
        for line, target in imports:
            reason = _verdict(target.split("."), allowed, pkg)
            if reason:
                findings.append(Finding("S1", _display(path), line, f"import {target}：{reason}"))
        for line, module, names in froms:
            key = ".".join(module.split(".")[1:]) if module.startswith("digital_human") else module
            public = gateway.get(key)
            if public is not None:
                findings.extend(_gateway_findings(path, line, key, names, public, pkg))
                continue
            if not key:
                # `from . import x`：x 基本都是子模块，逐个查白名单。
                for name in names:
                    reason = _verdict([name], allowed, pkg)
                    if reason:
                        findings.append(
                            Finding("S1", _display(path), line, f"from 包根 import {name}：{reason}")
                        )
                continue
            reason = _verdict(key.split("."), allowed, pkg)
            if reason:
                findings.append(Finding("S1", _display(path), line, f"from {key}：{reason}"))
                continue
            for name in names:
                sub = f"{key}.{name}"
                if name != "*" and _module_exists(sub, pkg):
                    sub_reason = _verdict(sub.split("."), allowed, pkg)
                    if sub_reason:
                        findings.append(
                            Finding("S1", _display(path), line, f"from {key} import {name}：{sub_reason}")
                        )
        for line, value in _module_refs(path):
            parts = _dyn_target(value, package)
            if parts is None:
                continue
            reason = _verdict(parts, allowed, pkg)
            if reason:
                findings.append(
                    Finding("S1", _display(path), line, f"动态引用 {value}：{reason}")
                )
    return findings


def _gateway_findings(
    path: Path, line: int, key: str, names: list[str], public: set[str], pkg: Path
) -> list[Finding]:
    findings: list[Finding] = []
    for name in names:
        if name == "*":
            findings.append(Finding("S1", _display(path), line, f"{key} import *：绕过 __all__"))
        elif _module_exists(f"{key}.{name}", pkg):
            findings.append(
                Finding("S1", _display(path), line, f"直接拿下层模块 {key}.{name}，不经网关")
            )
        elif name not in public:
            findings.append(
                Finding("S1", _display(path), line, f"{key} 包直取非公开名字 {name}")
            )
    return findings


# ---------- S2 ----------


def _token_hit(token: str, line: str) -> bool:
    """平台名精确匹配：中文名按子串，ASCII 的 id/地址按词边界（别把 mark 认成 ark）。"""
    if token.isascii():
        return re.search(rf"\b{re.escape(token)}\b", line) is not None
    return token in line


def _text_lines(text: str) -> set[int]:
    """注释与字符串（含 docstring）所在的行：品牌词兜底只看人写的字。"""
    lines: set[int] = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                lines.add(token.start[0])
        tree = ast.parse(text)
    except (SyntaxError, tokenize.TokenError):
        return lines
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            end = getattr(node, "end_lineno", node.lineno) or node.lineno
            lines.update(range(node.lineno, end + 1))
    return lines


def _code_vocabulary(files: list[Path]) -> set[str]:
    """整个包真代码里出现过的标识符：和代码同名的词不当品牌抓。"""
    words: set[str] = set()
    for path in files:
        text = path.read_text(encoding="utf-8")
        text_lines = _text_lines(text)
        for number, line in enumerate(text.splitlines(), 1):
            if number in text_lines:
                continue
            words.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", line))
    return words


def _check_s2(
    files: list[Path],
    platform_names: list[str],
    platform_urls: list[str],
    vocabulary: set[str],
) -> tuple[list[Finding], list[Finding]]:
    reds: list[Finding] = []
    warns: list[Finding] = []
    exact = [item for item in [*platform_names, *platform_urls] if item.strip()]
    for path in files:
        text = path.read_text(encoding="utf-8")
        text_lines = _text_lines(text)
        for number, line in enumerate(text.splitlines(), 1):
            hit = next((token for token in exact if _token_hit(token, line)), "")
            if hit:
                reds.append(Finding("S2", _display(path), number, f"命中平台名单「{hit}」"))
                continue
            short = next((token for token in VENDOR_SHORTHANDS if token in line), "")
            if short:
                reds.append(
                    Finding("S2", _display(path), number, f"平台简写「{short}」，要用界面显示名")
                )
                continue
            if number not in text_lines:
                continue
            # 清单外兜底：备注/文案里冒出别家品牌（如 MiniMax）也算红，不靠事先列名单。
            for match in BRAND_WORD.finditer(line):
                word = match.group(0)
                if word in vocabulary or word in NEUTRAL_WORDS:
                    continue
                reds.append(
                    Finding("S2", _display(path), number, f"清单外品牌词「{word}」")
                )
                break
    return reds, warns


# ---------- S5：厂商域名与小写厂商词 ----------


def _check_s5(
    files: list[Path], domains: list[str], words: list[str]
) -> list[Finding]:
    """业务层不许出现厂商域名与厂商词：全小写的写法 S2 的兜底抓不到。

    名单来自 `catalog` 的平台数据（`vendor_domains` / `vendor_words`），
    加一家平台时在清单里登记一次就行，别在这儿再抄一份。
    """
    findings: list[Finding] = []
    domain_list = [item.strip().lower() for item in domains if item.strip()]
    word_list = [
        (item, re.compile(rf"(?<![A-Za-z]){re.escape(item.lower())}(?![A-Za-z])"))
        for item in words
        if item.strip()
    ]
    for path in files:
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        ):
            low = line.lower()
            domain = next((item for item in domain_list if item in low), "")
            if domain:
                findings.append(
                    Finding("S5", _display(path), number, f"业务层写了厂商域名「{domain}」")
                )
                continue
            word = next((item for item, pattern in word_list if pattern.search(low)), "")
            if word:
                findings.append(
                    Finding("S5", _display(path), number, f"业务层写了厂商词「{word}」")
                )
    return findings


# ---------- R1：反向依赖 ----------


def _check_r1(files: list[Path], pkg: Path, business: set[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        package = _package_of(path, pkg)
        imports, froms = _scan_imports(path, pkg)
        for line, target in imports:
            if _is_business(target, business):
                findings.append(Finding("R1", _display(path), line, f"反向 import 业务层 {target}"))
        for line, module, names in froms:
            targets = [module, *[f"{module}.{name}" for name in names]]
            if any(_is_business(target, business) for target in targets):
                findings.append(
                    Finding("R1", _display(path), line, f"反向 import 业务层 {module or names}")
                )
        for line, value in _module_refs(path):
            parts = _dyn_target(value, package)
            if parts and _is_business(".".join(parts), business):
                findings.append(
                    Finding("R1", _display(path), line, f"动态反向引用业务层：{value}")
                )
    return findings


def _is_business(target: str, business: set[str]) -> bool:
    parts = target.split(".")
    if parts[0] == "digital_human":
        parts = parts[1:]
    return bool(parts) and parts[0] in business


# ---------- S3：业务层出现清单型号 ----------


def _check_s3(files: list[Path], model_ids: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        skipped = _skip_lines(text)
        for number, line in enumerate(text.splitlines(), 1):
            if number in skipped:
                continue
            model = next((item for item in model_ids if item and item in line), "")
            if model:
                findings.append(
                    Finding("S3", _display(path), number, f"业务层写了型号「{model}」")
                )
    return findings


# ---------- S4 ----------


PLATFORM_DEFINITION = re.compile(r"\bPLATFORMS\s*(?::[^=]*)?=")


def _skip_lines(text: str) -> set[int]:
    """注释行 + docstring 行：型号断言只看真代码，别拿说明文字开刀。"""
    skipped: set[int] = set()
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if not body:
                continue
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                end = getattr(first.value, "end_lineno", first.lineno) or first.lineno
                skipped.update(range(first.lineno, end + 1))
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            skipped.add(token.start[0])
    return skipped


def _check_s4(src: Path, model_ids: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    catalog = (src / "digital_human" / "models" / "catalog.py").resolve()
    for path in sorted(src.rglob("*.py")):
        if path.resolve() == catalog:
            continue
        text = path.read_text(encoding="utf-8")
        skipped = _skip_lines(text)
        for number, line in enumerate(text.splitlines(), 1):
            if number in skipped:
                continue
            model = next((item for item in model_ids if item and item in line), "")
            if model:
                findings.append(
                    Finding(
                        "S4", _display(path), number,
                        f"型号字面量「{model}」只许出现在 models/catalog.py",
                    )
                )
            if PLATFORM_DEFINITION.search(line):
                findings.append(
                    Finding("S4", _display(path), number, "平台清单只许定义在 models/catalog.py")
                )
    return findings


# ---------- 汇总 ----------


def load_whitelist(path: Path) -> list[str]:
    """一行一个模块名，`#` 后面是用途；空行忽略。"""
    entries: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            entries.append(line)
    return entries


def scan(
    src: Path,
    *,
    platform_names: list[str],
    platform_urls: list[str],
    model_ids: list[str],
    allowed: set[str],
    vendor_domains: list[str] | None = None,
    vendor_words: list[str] | None = None,
) -> tuple[list[Finding], list[Finding]]:
    """纯函数：给定源码根、白名单与名单，返回（红，告警）。测试也直接调它。"""
    pkg = src / "digital_human"
    all_files = sorted(pkg.rglob("*.py"))
    vendor_root = (pkg / "providers").resolve()
    model_root = (pkg / "models").resolve()
    vendor_files = [path for path in all_files if path.resolve().is_relative_to(vendor_root)]
    model_files = [path for path in all_files if path.resolve().is_relative_to(model_root)]
    business_files = [
        path for path in all_files if path not in vendor_files and path not in model_files
    ]
    # 业务层名单：包顶层的模块（不递归子包），去掉共享底座，未来新文件自动进来。
    business = {
        parts[1]
        for path in business_files
        if len(parts := _module_parts(path, pkg)) == 2 and parts[1] not in SHARED_MODULES
    }
    gateway = {name: _dunder_all(pkg / name / "__init__.py") for name in GATEWAYS}
    vocabulary = _code_vocabulary(all_files)
    reds: list[Finding] = []
    reds += _check_s1(business_files, pkg, allowed, gateway)
    s2_reds, warns = _check_s2(
        business_files, platform_names, platform_urls, vocabulary
    )
    reds += s2_reds
    reds += _check_s3(business_files, model_ids)
    reds += _check_s4(src, model_ids)
    reds += _check_s5(business_files, list(vendor_domains or ()), list(vendor_words or ()))
    reds += _check_r1([*vendor_files, *model_files], pkg, business)
    return reds, warns


def _catalog_data(src: Path) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    sys.path.insert(0, str(src))
    try:
        from digital_human.models import catalog
    except Exception as exc:
        print(f"读不到 models/catalog.py：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    names: list[str] = []
    urls: list[str] = []
    ids: list[str] = []
    domains: list[str] = []
    words: list[str] = []
    for item in catalog.platforms():
        names.extend([item.name, item.id])
        urls.append(item.base_url)
        urls.extend(item.consoles.values())
        domains.extend(item.vendor_domains)
        words.extend(item.vendor_words)
        for options in item.models.values():
            ids.extend(option.id for option in options)
    ids.extend(catalog.DEFAULT_MODELS.get(kind, "") for kind in catalog.KINDS)
    return (
        names,
        urls,
        sorted({item for item in ids if item}),
        sorted({item for item in domains if item}),
        sorted({item for item in words if item}),
    )


def main(argv: list[str] | None = None, src: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="模型接入结构断言（只读）")
    parser.add_argument("--check-only", action="store_true", help="只扫源码，不联网、不写 data/")
    args = parser.parse_args(argv)
    if not args.check_only:
        parser.print_usage()
        print("只支持 --check-only：python tools/accept_multi.py --check-only")
        return 2
    root = src or SRC
    if not (root / "digital_human").exists():
        print(f"找不到源码目录：{root}", file=sys.stderr)
        return 2
    if not WHITELIST_FILE.exists():
        print(f"找不到白名单：{WHITELIST_FILE}", file=sys.stderr)
        return 2

    allowed = set(load_whitelist(WHITELIST_FILE))
    names, urls, ids, domains, words = _catalog_data(root)
    try:
        reds, warns = scan(
            root,
            platform_names=names,
            platform_urls=urls,
            model_ids=ids,
            allowed=allowed,
            vendor_domains=domains,
            vendor_words=words,
        )
    except SyntaxError as exc:
        print(f"源码语法坏了，没法扫：{exc.filename}:{exc.lineno} {exc.msg}", file=sys.stderr)
        return 2

    for finding in reds:
        print(f"FAIL  {finding.render()}")
    for finding in warns:
        print(f"WARN  {finding.render()}")

    counts = {key: sum(1 for item in reds if item.check == key) for key in CHECK_TITLES}
    summary = "  ".join(f"{key}={value}" for key, value in counts.items())
    print(f"汇总：{summary}  告警={len(warns)}  红={len(reds)}")
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
