"""拖进来的一批路径 → 能用的文件：能不能收、不收怎么说、护栏都在这儿。

**这里只管"收不收"，不管"记在哪"。** 清单现在只活一份，在 `session.Session` 里
（软件只认"现在桌上摊着哪些文件"，D20）；退出即清，不落盘（D13）——
以前它跟着课件指纹存进 `data/courses/<课号>/materials.json`，正是"换份文件
就当换了人"那把身份钥匙的一部分，已经整根拆掉。

老师是把文件"拖进来"来表达"这一摊用它"，不是把文件交给我们保管，
所以这里绝不碰硬盘上的原文件。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .lesson import SUPPORTED_SUFFIXES, probe

# 老版本把笔记写在课件文件夹的 `备课笔记\\` 里。这里只有在**拖整个文件夹**时
# 还用它跳过那些旧文件——不读、不写、不删，就当不存在。
NOTE_DIR = "备课笔记"

# 误拖整个桌面 / 资料库时兜一下：先收够上限，把"还有多少没进"说清楚，不整批拒绝
FOLDER_LIMIT = 300
# 拖入时只探这些份：每份只翻头几页，但几百份一起探也会累加成几十秒。
# 超出的照收不误（漏判的代价只是"扫描版混进资料"，比让老师干等十几秒轻）。
PROBE_LIMIT = 24


def usable(file: Path) -> bool:
    """能进清单的文件：支持的格式、不是临时文件、不在备课笔记里。"""
    if not file.is_file() or file.suffix.lower() not in SUPPORTED_SUFFIXES:
        return False
    if file.name.startswith("~$") or any(part.startswith(".") for part in file.parts):
        return False
    return NOTE_DIR not in file.parts[:-1]


# 拒收也得说人话：老师拖错了要当场知道为什么，不能等他点了备课才报错
OFFICE_OLD = "老格式的 ppt 我打不开，另存成 pptx 再拖给我"
OFFICE_DOC = "老格式的 doc 我打不开，另存成 docx 或 PDF 再拖给我"
TEXT_UNSUPPORTED = "这个文本格式我打不开，另存成 docx、PDF 或 md 再拖给我"
WPS_UNSUPPORTED = "WPS 的这种文字格式我打不开，另存成 docx 或 PDF 再拖给我"
UNKNOWN = "这个我用不了"
EMPTY_FOLDER = "这个文件夹里没有 pptx / pdf / docx / md / html"

# 不同格式的“怎么办”不一样，不能都套成“老格式 doc”（遗留 21）。
_TEXT_SUFFIXES = {".txt", ".rtf", ".odt"}
_WPS_SUFFIXES = {".wps"}


def why_rejected(file: Path) -> str:
    """这个文件为什么不收，以及老师下一步该怎么另存。"""
    suffix = file.suffix.lower()
    if suffix == ".ppt":
        return OFFICE_OLD
    if suffix == ".doc":
        return OFFICE_DOC
    if suffix in _TEXT_SUFFIXES:
        return TEXT_UNSUPPORTED
    if suffix in _WPS_SUFFIXES:
        return WPS_UNSUPPORTED
    return UNKNOWN


def _skip_silently(file: Path) -> bool:
    """临时文件、隐藏目录、备课笔记里的东西：不是老师拖错了，别拿它报错。"""
    if file.name.startswith("~$") or any(part.startswith(".") for part in file.parts):
        return True
    return NOTE_DIR in file.parts[:-1]


def scan(
    paths: Iterable[str | Path], *, already_scanned: bool = False
) -> tuple[list[Path], list[str]]:
    """摊平一批拖进来的路径，同时把收不下的挨个说清楚。

    返回（收下的文件, 一句一句的人话）。文件夹递归摊平后按同一口径过滤；
    整个文件夹里一份能读的都没有时也要说一句，不能静默消失。

    两个护栏都在这里：文件夹超过 `FOLDER_LIMIT` 份先收前一批；
    加密/损坏、空文件当场挡掉。扫描版 PDF 不再拒收：它有真实页码，
    可以当当前文件，问到哪页再读哪页；但必须当场说明“主要是图”。

    `already_scanned=True`：调用方（桌宠）已经扫过一遍并把结果交过来了，这里只认路径、
    不再翻目录、不再探 PDF 头——同一批文件扫两遍，3400 个文件就是白卡 1 秒（审查问题 20）。
    """
    if already_scanned:
        result: list[Path] = []
        seen: set[str] = set()
        for raw in paths:
            path = Path(raw).expanduser()
            if not path.is_file() or not usable(path):
                continue
            key = str(path.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(path.resolve())
        return result, []
    result = []
    messages: list[str] = []
    seen: set[str] = set()

    def add(file: Path) -> None:
        key = str(file.resolve()).lower()
        if key in seen:
            return
        seen.add(key)
        result.append(file.resolve())

    def take(file: Path) -> None:
        try:
            if file.stat().st_size <= 0:
                messages.append(f"《{file.stem}》是空文件，先不用了")
                return
        except OSError:
            return
        add(file)

    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            candidates = [item for item in sorted(path.rglob("*")) if usable(item)]
            if not candidates:
                if EMPTY_FOLDER not in messages:
                    messages.append(EMPTY_FOLDER)
                continue
            if len(candidates) > FOLDER_LIMIT:
                messages.append(
                    f"文件太多，我只收了前 {FOLDER_LIMIT} 份，挑这一课要用的拖"
                )
                candidates = candidates[:FOLDER_LIMIT]
            for item in candidates:
                take(item)
            continue
        if not path.is_file():
            continue                       # 路径都没了：不是拖错，是过期，不出声
        if usable(path):
            take(path)
        elif not _skip_silently(path):
            messages.append(f"{path.name}：{why_rejected(path)}")
    return _drop_scanned(result, messages)


def _drop_scanned(files: list[Path], messages: list[str]) -> tuple[list[Path], list[str]]:
    """坏 PDF 挡掉；扫描版收下但说明能力边界。

    `PROBE_LIMIT` 只限制探测份数，不再决定“收不收”：排在后面的 PDF 即使
    没探到也会被收下，后续解析得到多少字就按多少字，不会静默丢失整份。
    """
    kept: list[Path] = []
    scanned: list[Path] = []
    for index, file in enumerate(files):
        if file.suffix.lower() != ".pdf":
            kept.append(file)
            continue
        if index < PROBE_LIMIT:
            check = probe(file)
            if check.chars <= 0 and check.pages <= 0:
                messages.append(f"《{file.stem}》打不开，可能加密或损坏，先不用了")
                continue
            if check.scanned:
                scanned.append(file)
        kept.append(file)
    if scanned:
        names = "、".join(f"《{file.stem}》" for file in scanned[:2])
        extra = f"等 {len(scanned)} 份" if len(scanned) > 2 else ""
        messages.append(
            f"{names}{extra}主要是图片：先收下，问到当前页时可读图；"
            "要整本书都能检索，请在设置里打开「图片识别」后重新备课"
        )
    return kept, messages


def expand(paths: Iterable[str | Path]) -> list[Path]:
    """只留收下的那几份（拒绝的话由 `scan` 负责）。"""
    return scan(paths)[0]
