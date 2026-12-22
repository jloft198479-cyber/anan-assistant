"""右键菜单、提示框、按键查询。

## 为什么菜单是自己画的

`TrackPopupMenu` 挂在桌宠窗口上**完全不能用**——桌宠是 `WS_EX_NOACTIVATE`，
系统菜单在它上面收不到任何输入：实测 ESC 关不掉，点菜单外面也关不掉，
主循环直接卡在 `TrackPopupMenu` 里出不来。

自己画的好处不止是能跑：菜单跟卡片一个视觉语言，而且**不抢焦点**。
抢焦点会打断老师正在放映的 PPT 全屏，那比菜单难看严重得多。
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes as wt

import numpy as np
from PIL import Image

from . import aa
from .avatar.scene import font
from .avatar.window import LayeredWindow, cursor_pos, work_area_at
from .config import MOD_VKS

_user32 = ctypes.WinDLL("user32", use_last_error=True)

MB_OK = 0x00000000
MB_YESNO = 0x00000004
IDYES = 6
MB_ICONINFORMATION = 0x00000040
MB_ICONWARNING = 0x00000030
VK_LBUTTON = 0x01

MENU_WIDTH = 184
MENU_ITEM_H = 34
MENU_PAD = 6
MENU_SEP_H = 9
MENU_FONT_PX = 14
MENU_RADIUS = 10
MENU_TIMEOUT_S = 12.0

MENU_BG = (255, 255, 255, 252)
MENU_BORDER = (214, 219, 228, 255)
MENU_TEXT = (32, 36, 46, 255)
MENU_HOVER = (232, 238, 250, 255)
MENU_SEP = (228, 231, 236, 255)
MENU_HINT = (140, 146, 158, 255)

MenuItem = tuple[str | None, str]

# 菜单项只在 PetWindow._menu_items() 里定义一处：静态表放在这儿只能当摆设，
# 还容易和真实菜单文案打架。

_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]


def key_down(vk: int) -> bool:
    """这个键现在还按着吗。

    全局问，不看焦点——桌宠窗口是 `WS_EX_NOACTIVATE`，从不激活，根本收不到
    按键消息。所以"按住说话"只能靠每帧问一次，而不是等键盘事件。
    """
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def mods_down(mods: frozenset[str]) -> bool:
    """组合键里的 Ctrl/Shift/Alt 是否都按着（左右任意一边都算）。"""
    return all(any(key_down(vk) for vk in MOD_VKS[name]) for name in mods)


def message_box(hwnd: int, text: str, title: str, warn: bool = False,
                confirm: bool = False) -> bool:
    """弹一句提示。`confirm=True` 时给「是/否」，返回是否点了「是」。"""
    flags = (MB_YESNO if confirm else MB_OK) | (
        MB_ICONWARNING if warn else MB_ICONINFORMATION
    )
    return _user32.MessageBoxW(hwnd, text, title, flags) == IDYES


class _BrowseInfo(ctypes.Structure):
    _fields_ = [
        ("hwndOwner", wt.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", wt.LPWSTR),
        ("lpszTitle", wt.LPCWSTR),
        ("ulFlags", wt.UINT),
        ("lpfn", ctypes.c_void_p),
        ("lParam", wt.LPARAM),
        ("iImage", ctypes.c_int),
    ]


_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
_shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(_BrowseInfo)]
_shell32.SHGetPathFromIDListW.restype = wt.BOOL
_shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wt.LPWSTR]
_ole32.CoTaskMemFree.restype = None
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

BIF_RETURNONLYFSDIRS = 0x0001
BIF_NEWDIALOGSTYLE = 0x0040
BIF_BROWSEINCLUDEFILES = 0x4000


def pick_folder(hwnd: int, title: str) -> str | None:
    """选一课的资料。点文件夹就是整个文件夹，点文件就是那个文件。

    用的是老式浏览框，不是资源管理器的新对话框：它能同时选文件夹和文件，
    而且不依赖 tkinter（桌宠早已不碰 Tk，重新拉进来会多一层窗口类）。
    代价是选的时候主循环停住——这几十秒里老师本来也在选东西。
    """
    import pythoncom

    display = ctypes.create_unicode_buffer(260)
    info = _BrowseInfo()
    info.hwndOwner = hwnd
    info.pszDisplayName = ctypes.cast(display, wt.LPWSTR)
    info.lpszTitle = title
    info.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_BROWSEINCLUDEFILES
    # 新式浏览框要求这条线程先初始化过 COM
    pythoncom.CoInitialize()
    try:
        pidl = _shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return None
        try:
            path = ctypes.create_unicode_buffer(1024)
            if not _shell32.SHGetPathFromIDListW(pidl, path):
                return None
            return path.value or None
        finally:
            _ole32.CoTaskMemFree(pidl)
    finally:
        pythoncom.CoUninitialize()


class PopupMenu:
    """一个会自己画、自己算命中、自己消失的小窗。

    不阻塞：建好后主循环照常跑，每帧调一次 `poll`，返回 `(是否结束, 选中项)`。
    """

    def __init__(self, items: tuple[MenuItem, ...], scale: float = 1.0) -> None:
        self._items = items
        self._scale = max(0.75, scale)
        self._window: LayeredWindow | None = None
        self._w = self._h = 0
        self._rows: list[tuple[int, int, int]] = []   # (菜单项序号, y 上沿, y 下沿)
        self._hover = -1
        self._chosen: str | None = None
        self._opened_at = 0.0

    # ---------- 生命周期 ----------

    def show_at(self, x: int | None = None, y: int | None = None) -> None:
        if x is None or y is None:
            x, y = cursor_pos()
        self._measure()
        # 贴着光标往右下展开；顶到边就往回收。按光标那块屏算，副屏上别被拽回主屏
        area_left, area_top, area_right, area_bottom = work_area_at(x, y)
        left = max(area_left, min(x, area_right - self._w))
        top = max(area_top, min(y, area_bottom - self._h))
        self._window = LayeredWindow(
            self._w, self._h, left, top, "menu", quit_on_destroy=False
        )
        self._window.on_click = self._on_click
        self._paint()
        self._opened_at = time.monotonic()

    def poll(self, now: float) -> tuple[bool, str | None]:
        """每帧问一次：菜单还在吗，选了哪项。所有关闭路径都从这里走。"""
        if self._window is None:
            return True, None

        if self._chosen is not None:
            action = self._chosen
            self._close()
            return True, action

        if now - self._opened_at > MENU_TIMEOUT_S:
            self._close()
            return True, None

        # 点菜单外面就收起来。窗口是 NOACTIVATE，SetCapture 抓不住鼠标，
        # 所以只能自己盯着左键——60ms 的延迟对"点别处"这件事完全够。
        if key_down(VK_LBUTTON):
            x, y = cursor_pos()
            if not self._inside(x, y):
                self._close()
                return True, None

        self._update_hover()
        return False, None

    def close(self) -> None:
        self._close()

    def _close(self) -> None:
        window, self._window = self._window, None
        if window is not None:
            window.destroy()

    # ---------- 几何 ----------

    def _measure(self) -> None:
        rows = sum(1 for label, _ in self._items if label is not None)
        seps = sum(1 for label, _ in self._items if label is None)
        s = self._scale
        self._pad = round(MENU_PAD * s)
        self._item = round(MENU_ITEM_H * s)
        self._sep = round(MENU_SEP_H * s)
        self._w = round(MENU_WIDTH * s)
        self._h = self._pad * 2 + rows * self._item + seps * self._sep
        self._radius = round(MENU_RADIUS * s)
        self._font = font(max(11, round(MENU_FONT_PX * s)))
        self._font_hint = font(max(10, round(12 * s)))    # 说明行小一号，不抢菜单项

        self._rows = []
        top = self._pad
        for index, (label, _action) in enumerate(self._items):
            if label is None:
                top += self._sep
                continue
            self._rows.append((index, top, top + self._item))
            top += self._item

    def _inside(self, x: int, y: int) -> bool:
        return bool(self._window) and (
            self._window.x <= x < self._window.x + self._w
            and self._window.y <= y < self._window.y + self._h
        )

    def _index_at(self, x: int, y: int) -> int:
        for index, top, bottom in self._rows:
            if top <= y < bottom:
                return index
        return -1

    # ---------- 绘制 ----------

    def _paint(self) -> None:
        window = self._window
        if window is None:
            return
        canvas = aa.Canvas((self._w, self._h))
        canvas.rounded_rectangle(
            (0, 0, self._w - 1, self._h - 1),
            radius=self._radius,
            fill=MENU_BG,
            outline=MENU_BORDER,
            width=1,
        )
        for index, top, bottom in self._rows:
            label = self._items[index][0] or ""
            # action 为空的是说明行（「也可以直接拖给我」）：只是小字，不接点击
            hint = not self._items[index][1]
            if index == self._hover and not hint:
                canvas.rounded_rectangle(
                    (self._pad - 3, top - 2, self._w - self._pad + 3, bottom - 2),
                    radius=max(4, self._radius - 2),
                    fill=MENU_HOVER,
                )
            canvas.text(
                (self._pad + self._item // 2, (top + bottom) // 2),
                label,
                font=self._font_hint if hint else self._font,
                fill=MENU_HINT if hint else MENU_TEXT,
                anchor="lm",
            )
        # 分隔线画在行与行之间的空隙里
        top = self._pad
        for label, _action in self._items:
            if label is None:
                middle = top + self._sep // 2
                canvas.line(
                    [(self._pad + 4, middle), (self._w - self._pad - 4, middle)], fill=MENU_SEP
                )
                top += self._sep
            else:
                top += self._item
        bgra = _to_bgra(canvas.finish())
        window.set_hit_map(bgra[:, :, 3])
        window.push(bgra)

    def _update_hover(self) -> None:
        if self._window is None:
            return
        x, y = cursor_pos()
        index = self._index_at(x - self._window.x, y - self._window.y)
        if index >= 0 and not self._items[index][1]:
            index = -1                     # 说明行不亮也不接点击
        if index == self._hover:
            return
        self._hover = index
        self._paint()

    def _on_click(self, x: int, y: int) -> None:
        index = self._index_at(x, y)
        if index >= 0 and self._items[index][1]:
            self._chosen = self._items[index][1]


def _to_bgra(image: Image.Image) -> np.ndarray:
    """PIL 直通 alpha → 预乘 BGRA，`UpdateLayeredWindow` 只认后者。"""
    array = np.asarray(image.convert("RGBA"), dtype=np.float32)
    alpha = array[:, :, 3:4] / 255.0
    array[:, :, :3] *= alpha
    return array.astype(np.uint8)[:, :, [2, 1, 0, 3]]
