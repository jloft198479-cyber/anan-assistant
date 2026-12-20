"""把用户画好的形象包装进软件：选文件夹或 zip，体检过了才收。

三条口径：
- **判定只认 `load_pack`**：运行时怎么判，导入就怎么判，不另写一套。
- **必画缺了不拒收**：运行时缺图一律退回待机，所以"只画了 8 张"是合法状态，
  缺的只在报告里说一句"这些时刻会显示待机"。
- **写得进去才算导入**：先在同盘暂存目录里拷一份、在那上面体检，通过了才换到
  正式位置；同名覆盖前备份一份，坏在半路能退回去。
"""

from __future__ import annotations

import difflib
import errno
import json
import re
import shutil
import time
import uuid
import wave
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from ..sound import RECIPES
from .library import builtin_choices, builtin_root, is_portable, user_root
from .pack import FRAMES, MANIFEST, AvatarError, load_pack
from .slots import NAMES, OPTIONAL, REQUIRED

# 窗口 = canvas × 2 + 留白（scene.py）。1366×768 笔记本可用高约 728，按这个留余量。
MAX_W, MAX_H = 480, 350
MIN_W, MIN_H = 60, 100
MAX_ID = 40
# 正常形象包只有几 MB；设上限是为了拦住"选错文件夹"和恶意压缩包，不是卡正常用户。
MAX_PACK_BYTES = 200 * 1024 * 1024
MAX_PACK_FILES = 5000
_CHUNK = 1 << 20

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul"} | {
    f"{kind}{i}" for kind in ("com", "lpt") for i in range(1, 10)
}


@dataclass
class ImportResult:
    ok: bool
    pack_id: str = ""
    display: str = ""
    message: str = ""
    details: list[str] = field(default_factory=list)
    needs_overwrite: bool = False


class _Reject(Exception):
    """硬门槛没过。消息直接给用户看，说人话。"""


def decode_zip_name(name: str, flags: int) -> str:
    """导出 Windows 自带压缩打的包：中文名按 GBK 存，且不写 UTF-8 标记。

    zipfile 只能按 cp437 解，结果是乱码；这里按 cp437 还原成字节再用 gb18030 读。
    """
    if flags & 0x800:
        return name
    try:
        return name.encode("cp437").decode("gb18030")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _safe_id(name: str) -> str | None:
    name = name.strip()
    if not name or len(name) > MAX_ID:
        return None
    # 点开头会被列表扫描跳过（防导入残留），所以从源头就不许用
    if _BAD_CHARS.search(name) or name.startswith(".") or name.rstrip(" .") != name:
        return None
    if name.split(".")[0].lower() in _RESERVED:
        return None
    return name


def _find_pack_root(base: Path) -> Path:
    if (base / MANIFEST).is_file():
        return base
    try:
        kids = [p for p in sorted(base.iterdir())
                if p.is_dir() and not p.name.startswith(".")
                and (p / MANIFEST).is_file()]
    except OSError:
        kids = []
    if len(kids) == 1:
        return kids[0]
    raise _Reject("没找到 avatar.json：请选中形象包文件夹本身（里面有 avatar.json 和 frames）")


def _too_big() -> str:
    return (
        f"这个包太大了（超过 {MAX_PACK_BYTES // (1024 * 1024)} MB 或 {MAX_PACK_FILES} 个文件）。"
        "形象包一般只有几 MB，检查一下是不是选错文件夹了"
    )


def _check_folder_size(root: Path) -> None:
    total = 0
    count = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        count += 1
        total += path.stat().st_size
        if count > MAX_PACK_FILES or total > MAX_PACK_BYTES:
            raise _Reject(_too_big())


def _extract_zip(source: Path, stage: Path) -> None:
    total = 0
    count = 0
    with zipfile.ZipFile(source) as zf:
        for info in zf.infolist():
            name = decode_zip_name(info.filename, info.flag_bits)
            if info.is_dir() or name.startswith("__MACOSX/"):
                continue
            rel = Path(name.replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts or re.match(r"^[A-Za-z]:", name):
                raise _Reject(f"压缩包里有不安全的路径：{name}（不许用 .. 或绝对路径）")
            count += 1
            if count > MAX_PACK_FILES:
                raise _Reject(_too_big())
            dest = stage.joinpath(*rel.parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            # 按实际解出来的字节数算，不信清单里写的大小（zip 炸弹可以谎报）
            with zf.open(info) as src, open(dest, "wb") as out:
                while chunk := src.read(_CHUNK):
                    total += len(chunk)
                    if total > MAX_PACK_BYTES:
                        raise _Reject(_too_big())
                    out.write(chunk)


def _read_spec(root: Path) -> dict:
    try:
        spec = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _Reject(f"avatar.json 读不出来：{exc}") from exc
    if not isinstance(spec, dict):
        raise _Reject("avatar.json 不是一个对象，检查一下括号和外层结构")
    return spec


def _check_paths(root: Path, spec: dict) -> dict:
    """包内路径检查要在 load_pack 之前：它是先拼路径再开文件，事后查就晚了。"""
    states = spec.get("states")
    if not isinstance(states, dict) or not states:
        raise _Reject("avatar.json 里没有 states：要写清楚每个时机对应哪几张图")
    for state, files in states.items():
        if not isinstance(files, list) or not files:
            raise _Reject(f"「{state}」下面要列图片文件名，现在不是一张清单")
        for raw in files:
            rel = Path(str(raw).replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts:
                raise _Reject(f"图片路径不许用 .. 或绝对路径：{raw}")
            if not (root / FRAMES / rel).is_file():
                raise _Reject(f"缺少图片：frames/{raw}")
    return states


def _check_canvas(pack) -> None:
    width, height = pack.size
    if not (MIN_W <= width <= MAX_W and MIN_H <= height <= MAX_H):
        raise _Reject(
            f"画布 {width}×{height} 放不下：窗口是画布的 2 倍再加留白。"
            f"缩到宽 {MIN_W}–{MAX_W}、高 {MIN_H}–{MAX_H}，想更大用滚轮放大"
        )


def _hints(root: Path, spec: dict, states: dict, pack) -> list[str]:
    notes: list[str] = []
    names = set(states)

    missing = [name for name in REQUIRED if name not in names]
    if missing:
        notes.append(f"还缺 {'、'.join(missing)}；这几个时刻会显示待机，不影响运行")
    absent = [name for name in OPTIONAL if name not in names]
    if absent:
        notes.append(f"没做：{'、'.join(absent)}（可选，不影响运行）")

    for name in sorted(names - NAMES):
        close = _closest(name)
        guess = f"，是不是想写「{close}」？" if close else ""
        notes.append(f"「{name}」不在时机清单里，永远播不到{guess}")

    frames = len(states.get("speaking", ()))
    if not frames:
        notes.append("没有 speaking：说话时嘴不会动")
    elif frames == 1:
        notes.append("speaking 只有 1 帧：说话时嘴不动")
    elif frames == 2:
        notes.append("speaking 只有 2 帧：说话时只有张/合两态")
    elif not pack.mouth:
        notes.append("没写口型映射（mouth），第三帧不会显示")

    # 尺寸一律拿"补齐后的实际帧尺寸"比：canvas 是屏幕逻辑尺寸，素材可以是 2 倍图
    odd = _odd_sizes(root, states, pack.states["idle"][0].size)
    if odd:
        shown = "、".join(odd[:3]) + ("…" if len(odd) > 3 else "")
        notes.append(f"{len(odd)} 张尺寸和画布不一致（{shown}），已自动补透明边；建议重出")

    notes.extend(_sound_notes(root))
    return notes


def _closest(name: str) -> str:
    match = difflib.get_close_matches(name.lower(), sorted(NAMES), n=1, cutoff=0.6)
    return match[0] if match else ""


def _odd_sizes(root: Path, states: dict, size: tuple[int, int]) -> list[str]:
    odd: list[str] = []
    for files in states.values():
        for raw in files:
            path = root / FRAMES / str(raw)
            try:
                with Image.open(path) as image:
                    if image.size != size:
                        odd.append(path.name)
            except OSError:
                continue
    return odd


def _sound_notes(root: Path) -> list[str]:
    folder = root / "sounds"
    if not folder.is_dir():
        return []
    notes = []
    valid = "、".join(sorted(RECIPES))
    for path in sorted(folder.glob("*.wav")):
        if path.stem not in RECIPES:
            notes.append(f"「{path.name}」永远播不到（状态音只有 {valid} 这 5 个名字）")
            continue
        try:
            with wave.open(str(path), "rb") as fp:
                seconds = fp.getnframes() / max(fp.getframerate(), 1)
        except (OSError, EOFError, wave.Error):
            notes.append(f"「{path.name}」读不出来，会改用内置合成音")
            continue
        if seconds > 2.0:
            notes.append(f"「{path.name}」{seconds:.1f} 秒，超过 2 秒；它是回执，不是音乐")
    return notes


def _display(spec: dict, root: Path) -> str:
    return str(spec.get("name") or root.name)


def _install(root: Path, pack_id: str) -> str | None:
    """换到正式位置。返回备份目录名（没覆盖则为 None）；失败会把旧包放回去。"""
    target = user_root() / pack_id
    backup: Path | None = None
    if target.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{pack_id}.bak-{stamp}")
        for old in user_root().iterdir():
            if old.name.startswith(f"{pack_id}.bak-") and old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        target.rename(backup)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        root.rename(target)
    except OSError:
        if backup is not None and not target.exists():
            backup.rename(target)
        raise
    return backup.name if backup is not None else None


def import_pack(source: str | Path, *, overwrite: bool = False) -> ImportResult:
    """导一个形象包。`overwrite=True` 只用于用户确认过"覆盖已有同名包"。"""
    source = Path(source)
    stage = user_root() / f".import-{uuid.uuid4().hex[:8]}"
    try:
        if source.is_dir():
            root = _find_pack_root(source)
            _check_folder_size(root)
            shutil.copytree(root, stage)
            root = stage
        elif source.is_file() and zipfile.is_zipfile(source):
            _extract_zip(source, stage)
            root = _find_pack_root(stage)
        elif source.is_file():
            raise _Reject("只认文件夹和 zip：这个文件不是压缩包")
        else:
            raise _Reject("找不到这个文件或文件夹，可能被移走了")

        spec = _read_spec(root)
        pack_id = _safe_id(str(spec.get("name") or root.name))
        display = _display(spec, root)
        if pack_id is None:
            raise _Reject(
                f"名字「{display}」不能当文件夹名（别含 <>:\"/\\|?* ，"
                "别以点开头或空格、点结尾），改名后再导"
            )
        builtin_shown = {name.strip().casefold() for _id, name, _origin in builtin_choices()}
        if (builtin_root() / pack_id).is_dir() or display.strip().casefold() in builtin_shown:
            raise _Reject(f"「{display}」和自带形象重名了，改个名字（avatar.json 里的 name）再导")

        states = _check_paths(root, spec)
        try:
            pack = load_pack(root)
        except (AvatarError, OSError, ValueError, TypeError, IndexError) as exc:
            raise _Reject(f"这个包跑不起来：{exc}") from exc
        _check_canvas(pack)

        target = user_root() / pack_id
        if target.exists() and not overwrite:
            return ImportResult(
                ok=False, pack_id=pack_id, display=display, needs_overwrite=True,
                message=f"已经有一个叫「{display}」的包，要覆盖它吗？（旧的那份会留一个备份）",
            )

        backup = _install(root, pack_id)
        notes = _hints(target, spec, states, pack)
        message = f"「{display}」已导入。选它以后，重开桌宠才会出现。"
        if backup:
            notes.insert(0, f"旧的那份备份成了 {backup}")
        if not is_portable():
            notes.insert(0, "提示：软件目录不可写，形象存在系统用户文件夹里，不会跟着本文件夹拷走")
        return ImportResult(True, pack_id, display, message, notes)
    except _Reject as exc:
        return ImportResult(False, message=str(exc))
    except zipfile.BadZipFile as exc:
        return ImportResult(False, message=f"压缩包读不动，可能没拷完整：重新打包再试\n（{exc}）")
    except OSError as exc:
        return ImportResult(False, message=_io_failure(exc))
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def _io_failure(exc: OSError) -> str:
    reason = {
        errno.ENOSPC: "磁盘满了",
        errno.EROFS: "目标位置不让写（U 盘写保护？）",
        errno.EACCES: "没有写入权限，或者文件正被杀毒软件占着",
        errno.EPERM: "没有写入权限，或者文件正被杀毒软件占着",
    }.get(exc.errno)
    head = f"没导进来：{reason}" if reason else "没导进来：读写文件时出错了"
    return f"{head}。腾点空间、换个位置，或稍后再试。\n（{exc}）"
