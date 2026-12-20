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
UNKNOWN = "这个我用不了"
EMPTY_FOLDER = "这个文件夹里没有 pptx / pdf / docx / md / html"

# docx、网页都能读了（`lesson._parse_docx` / `lesson._html_text`），要拒的只剩老 .doc、txt 等办公格式
_DOC_SUFFIXES = {".doc", ".txt", ".rtf", ".odt", ".wps"}


def why_rejected(file: Path) -> str:
    """这个文件为什么不收。"""
    suffix = file.suffix.lower()
    if suffix == ".ppt":
        return OFFICE_OLD
    if suffix in _DOC_SUFFIXES:
        return OFFICE_DOC
    return UNKNOWN


def _skip_silently(file: Path) -> bool:
    """临时文件、隐藏目录、备课笔记里的东西：不是老师拖错了，别拿它报错。"""
    if file.name.startswith("~$") or any(part.startswith(".") for part in file.parts):
        return True
    return NOTE_DIR in file.parts[:-1]


def scan(paths: Iterable[str | Path]) -> tuple[list[Path], list[str]]:
    """摊平一批拖进来的路径，同时把收不下的挨个说清楚。

    返回（收下的文件, 一句一句的人话）。文件夹递归摊平后按同一口径过滤；
    整个文件夹里一份能读的都没有时也要说一句，不能静默消失。

    两个护栏都在这里：文件夹超过 `FOLDER_LIMIT` 份先收前一批；
    头部几页全是图的 pdf（扫描版）当场挡在外面——它进了漏斗也是 0 字，
    白白占一个额度位置，还让老师以为"这份它读过"。
    """
    result: list[Path] = []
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
    """扫描版和打不开的 pdf 当场说一句，并且不进清单——不占额度，也不装懂。"""
    kept: list[Path] = []
    for index, file in enumerate(files):
        if index >= PROBE_LIMIT or file.suffix.lower() != ".pdf":
            kept.append(file)
            continue
        check = probe(file)
        if check.scanned:
            messages.append(f"《{file.stem}》看着像扫描版（只有图、没有文字），先不用了")
            continue
        if check.chars <= 0 and check.pages <= 0:
            messages.append(f"《{file.stem}》打不开，可能加密或损坏，先不用了")
            continue
        kept.append(file)
    return kept, messages


def expand(paths: Iterable[str | Path]) -> list[Path]:
    """只留收下的那几份（拒绝的话由 `scan` 负责）。"""
    return scan(paths)[0]
