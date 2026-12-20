"""往窗口里拖文件：拖拽高亮 + 松手拿到路径。

Win32 的 `WM_DROPFILES` 只在松手那一刻给一次消息，看不到"正悬在上面"，做不出
跟着手变亮的框。所以这里用 OLE 的 `IDropTarget`：`DragEnter / DragOver /
DragLeave` 三个回调一进来就通知界面，松手在 `Drop` 里取路径。

OLE 注册失败（少见）时退回 `WM_DROPFILES`：照样能收文件，只是没有悬停高亮。
"""

# ruff: noqa: BLE001, S110, RUF012
# OLE 与 Shell 的调用随时抛任意 COM 错误，这类地方只能兜住不往上炸。

from __future__ import annotations

import os
import struct
from collections.abc import Callable

import pythoncom

DROPEFFECT_COPY = 1

OnState = Callable[[bool], None]          # True=拖进框里，False=拖出去
OnFiles = Callable[[list[str]], None]

try:                                      # 打包版里 win32com 一定有；纯源码跑测试时兜底
    from win32com.shell import shell as _shell
    from win32com.shell import shellcon as _shellcon
except Exception:                         # pragma: no cover - 只在缺 pywin32 时走到
    _shell = _shellcon = None

# CF_HDROP 是剪贴板格式编号 15。pythoncom 里**没有** CF_HDROP 这个名字，
# 早先写成 pythoncom.CF_HDROP 会当场 AttributeError，表现就是悬停能亮、
# 松手文件却进不来（异常发生在 Drop 里，OLE 只当这次拖放失败）。
CF_HDROP = 15


def parse_dropfiles(buffer: bytes) -> list[str]:
    r"""拆 `CF_HDROP` 的 HGLOBAL 内存：20 字节头 + 一串以 `\0` 结尾的路径。

    宽字符（fWide=1）是现在的常规；老程序可能给 ANSI，`pFiles` 后面按字节读。
    路径坏掉就跳过，不让一个坏字符把整次拖拽废掉。
    """
    if len(buffer) < 20:
        return []
    _p_files, _x, _y, _nc, wide = struct.unpack_from("<IiiII", buffer, 0)
    body = buffer[20:]
    paths: list[str] = []
    if wide:
        text = body.decode("utf-16-le", errors="ignore")
        paths = [part for part in text.split("\x00") if part]
    else:
        text = body.decode("mbcs", errors="ignore")
        paths = [part for part in text.split("\x00") if part]
    return [path for path in paths if path.strip()]


def _hdrop_bytes(got) -> bytes | None:
    """把 `GetData` 的返回值拆成 CF_HDROP 那截内存。

    pywin32 两种返回形状都见过：老的是 `(bytes, tymed)` 元组，新的是
    `PySTGMEDIUM` 对象（真机上从资源管理器拖多份时就碰上了，`.data` 才是内存）。
    只认元组不认对象，表现就是悬停能亮、松手一份都进不来。
    """
    if isinstance(got, tuple):
        got = got[0]
    blob = getattr(got, "data", got)
    if isinstance(blob, (bytes, bytearray, memoryview)):
        return bytes(blob)
    return None


def _paths_of(data) -> list[str]:
    """从 OLE 的 IDataObject 里取路径：先按 CF_HDROP 读内存，再退回 Shell 接口。"""
    try:
        fmt = (CF_HDROP, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL)
        got = data.GetData(fmt)
        blob = _hdrop_bytes(got)
        if blob is None:
            _trace(f"CF_HDROP 给的不是内存（{type(got).__name__}）")
        else:
            paths = parse_dropfiles(blob)
            if paths:
                return paths
            _trace("CF_HDROP 内存里没解析出路径", blob[:64])
    except Exception as exc:
        _trace(f"CF_HDROP 取不到：{type(exc).__name__}: {exc}")
    if _shell is None or _shellcon is None:
        _trace("装的是纯源码，没有 Shell 兜底")
        return []
    try:
        array = _shell.SHCreateShellItemArrayFromDataObject(data)
        count = array.GetCount()
        if count <= 0:
            _trace("Shell 兜底拿到 0 项")
            return []
        return [
            array.GetItemAt(i).GetDisplayName(_shellcon.SIGDN_FILESYSPATH)
            for i in range(count)
        ]
    except Exception as exc:
        _trace(f"Shell 兜底也失败：{type(exc).__name__}: {exc}")
        return []


def _trace(message: str, detail: bytes = b"") -> None:
    from .config import log

    text = f"拖放取路径失败：{message}"
    if detail:
        text += f" 头: {detail.hex()}"
    log(text)


class DropTarget:
    """OLE 拖放目标。方法名和签名由 OLE 定死，不能改。

    返回值只给"允许的效果"这一个整数：HRESULT 由 pywin32 按异常自己生成。
    多塞一个 `S_OK` 进去会让 OLE 收到错位的返回值，表现就是松手后文件进不来。
    """

    _com_interfaces_ = [pythoncom.IID_IDropTarget]
    _public_methods_ = ["DragEnter", "DragOver", "DragLeave", "Drop"]

    def __init__(self, on_state: OnState, on_files: OnFiles) -> None:
        self._on_state = on_state
        self._on_files = on_files
        self._hot = False

    def _set_hot(self, hot: bool) -> None:
        if hot != self._hot:
            self._hot = hot
            self._on_state(hot)

    def DragEnter(self, data, keys, point, effect):
        self._set_hot(True)
        return DROPEFFECT_COPY

    def DragOver(self, keys, point, effect):
        self._set_hot(True)
        return DROPEFFECT_COPY

    def DragLeave(self):
        self._set_hot(False)

    def Drop(self, data, keys, point, effect):
        paths = _paths_of(data)
        self._set_hot(False)
        if not paths:
            return 0
        from .config import log

        log(f"拖进课件框 {len(paths)} 项：{'、'.join(os.path.basename(path) for path in paths)}")
        self._on_files(paths)
        return DROPEFFECT_COPY


def attach(hwnd: int, on_state: OnState, on_files: OnFiles):
    """给窗口挂上拖放。返回 (句柄, 是否支持悬停高亮)。"""
    try:
        # 拖放是 OLE 的事，光 CoInitialize 不够：必须 OleInitialize，
        # 否则 RegisterDragDrop 直接失败（挂了以后 WM_DROPFILES 的退路也没有高亮）。
        pythoncom.OleInitialize()
    except Exception:
        pass
    target = DropTarget(on_state, on_files)
    try:
        # RegisterDragDrop 要的是 COM 对象，普通 Python 类直接塞会报
        # "argument is not a COM object"，必须用 util.wrap 包一层。
        from win32com.server import util

        com_target = util.wrap(target, pythoncom.IID_IDropTarget)
        pythoncom.RegisterDragDrop(hwnd, com_target)
        return com_target, True
    except Exception as exc:
        from .config import log

        log(f"OLE 拖放挂不上（退回松手才收文件）：{type(exc).__name__}: {exc}")
        try:
            import ctypes

            ctypes.windll.shell32.DragAcceptFiles(ctypes.c_void_p(hwnd), True)
        except Exception:
            pass
        return None, False


def detach(hwnd: int, handle) -> None:
    try:
        if handle is not None:
            pythoncom.RevokeDragDrop(hwnd)
    except Exception:
        pass
