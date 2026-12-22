"""命令候选窗：输入框打 `/` 时贴在它外侧的一小条列表。

为什么用**原生 LISTBOX**：键盘从头到尾在输入框里（老师还在打字），候选只是
"看得见、上下能选"；光标和输入法都不搬过去，所以不抢焦点、不做自绘命中。
显示用 `SW_SHOWNOACTIVATE`，和面板同一条规矩：谁也别把老师正放着的 PPT 挤下去。
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes as wt

from .avatar.window import WNDCLASSW, WNDPROC
from .bar import BG, FIELD, HONEY, INK

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

WM_DESTROY = 0x0002
WM_ERASEBKGND = 0x0014
WM_PAINT = 0x000F
WM_SETFONT = 0x0030
WM_CTLCOLORLISTBOX = 0x0134
WM_DRAWITEM = 0x002B
WM_LBUTTONUP = 0x0202
WM_COMMAND = 0x0111

LB_ADDSTRING = 0x0180
LB_RESETCONTENT = 0x0184
LB_SETCURSEL = 0x0186
LB_GETCURSEL = 0x0188
LB_SETITEMHEIGHT = 0x01A0
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LBS_NOTIFY = 0x0001          # 选中变了要告诉父窗：不回写，下一帧就把鼠标选中的行拨回去
LBS_OWNERDRAWFIXED = 0x0010
LBS_HASSTRINGS = 0x0040
LBS_NOINTEGRALHEIGHT = 0x0100   # 系统会把列表高度凑成整行，第三行会被裁掉
ODS_SELECTED = 0x0001
LBN_SELCHANGE = 1             # 列表把"选中项变了"告诉父窗（鼠标点行）
DT_LEFT = 0x0000
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
NULL_BRUSH = 5

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

PAD = 4                       # 列表离窗边：留一圈底，边界才看得见
ROW_H = 24                    # 每行高
TEXT_PAD = 14                 # 行内文字离左边：和输入框里的光标同一条竖线
FONT_PX = 13
FONT_FACE = "Microsoft YaHei UI"
SELECTED_BG = (58, 46, 33)    # 选中行底色：比 FIELD 亮一档，不用系统蓝
CLASS_NAME = "DigitalHumanCmdPopup"


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL), ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class DRAWITEMSTRUCT(ctypes.Structure):
    """LISTBOX 自绘（LBS_OWNERDRAWFIXED）交给父窗的数据：第几项、选中没有、画在哪。"""

    _fields_ = [
        ("CtlType", wt.UINT), ("CtlID", wt.UINT), ("itemID", wt.UINT),
        ("itemAction", wt.UINT), ("itemState", wt.UINT),
        ("hwndItem", wt.HWND), ("hDC", wt.HDC), ("rcItem", wt.RECT),
        ("itemData", ctypes.c_size_t),
    ]


_user32.CreateWindowExW.restype = wt.HWND
_user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
_user32.RegisterClassW.restype = wt.ATOM
_user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.CallWindowProcW.restype = ctypes.c_ssize_t
_user32.CallWindowProcW.argtypes = [
    ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.IsWindowVisible.restype = wt.BOOL
_user32.IsWindowVisible.argtypes = [wt.HWND]
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.UINT,
]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.FillRect.restype = ctypes.c_int
_user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
_kernel32.GetModuleHandleW.restype = wt.HINSTANCE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
_gdi32.CreateSolidBrush.restype = wt.HBRUSH
_gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi32.CreatePen.restype = wt.HPEN
_gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
_gdi32.CreateRoundRectRgn.restype = wt.HRGN
_gdi32.CreateRoundRectRgn.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
_gdi32.RoundRect.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int,
]
_gdi32.GetStockObject.restype = wt.HGDIOBJ
_gdi32.GetStockObject.argtypes = [ctypes.c_int]
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
_gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
_user32.SetWindowRgn.restype = ctypes.c_int
_user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
_user32.DrawTextW.argtypes = [
    wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT,
]
_user32.BeginPaint.restype = wt.HDC
_user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
_gdi32.CreateFontW.restype = wt.HFONT
_gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.DWORD, wt.LPCWSTR,
]
_gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
_gdi32.SetBkColor.argtypes = [wt.HDC, wt.COLORREF]

GWLP_WNDPROC = -4
FW_NORMAL = 400
CLEARTYPE_QUALITY = 5

_class_done = False
_default_proc: WNDPROC | None = None


def _rgb(color: tuple[int, ...]) -> int:
    return color[0] | (color[1] << 8) | (color[2] << 16)


def _ensure_class() -> None:
    global _class_done, _default_proc
    if _class_done:
        return
    _default_proc = WNDPROC(lambda h, m, w, p: _user32.DefWindowProcW(h, m, w, p))
    wc = WNDCLASSW()
    wc.lpfnWndProc = ctypes.cast(_default_proc, ctypes.c_void_p)
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    wc.lpszClassName = CLASS_NAME
    if not _user32.RegisterClassW(ctypes.byref(wc)):
        error = ctypes.get_last_error()
        if error != 1410:                 # 1410 = 类已注册
            raise OSError(f"命令候选窗注册失败，错误码 {error}")
    _class_done = True


def height_for(rows: int) -> int:
    """候选窗该多高：一行一个命令，四周各留 PAD。"""
    return PAD * 2 + max(1, rows) * ROW_H


class CommandPopup:
    """一扇小浮层 + 一枚 LISTBOX。第一次真要用时才建窗。"""

    def __init__(self) -> None:
        self._hwnd = 0
        self._list = 0
        self._proc = WNDPROC(self._wndproc)
        # 列表要自己接鼠标松手：LISTBOX 只在"选中项变了"时才通知父窗，
        # 点一条本来就高亮的行什么消息都不发——那正是老师想直接点的那一下。
        self._list_proc = WNDPROC(self._list_wndproc)
        self._list_old = 0
        self.on_pick: Callable[[int], None] | None = None
        self.on_select: Callable[[int], None] | None = None
        self._bg = _gdi32.CreateSolidBrush(_rgb(BG))
        self._field = _gdi32.CreateSolidBrush(_rgb(FIELD))
        self._selected_bg = _gdi32.CreateSolidBrush(_rgb(SELECTED_BG))
        self._frame_pen = _gdi32.CreatePen(0, 1, _rgb((62, 50, 37)))
        self._font = _gdi32.CreateFontW(
            -FONT_PX, 0, 0, 0, FW_NORMAL, 0, 0, 0,
            1, 0, 0, CLEARTYPE_QUALITY, 0, FONT_FACE,
        )
        self._items: tuple[str, ...] = ()
        self._selected = -1
        self._at: tuple[int, int, int, int] | None = None   # x, y, w, h

    @property
    def hwnd(self) -> int:
        return self._hwnd

    @property
    def items(self) -> tuple[str, ...]:
        return self._items

    @staticmethod
    def height_for(rows: int) -> int:
        return height_for(rows)

    def move(self, x: int, y: int, width: int, rows: int) -> None:
        """摆到屏幕某点；还没建窗就只记下来，`show` 时一起用。"""
        self._at = (x, y, width, height_for(rows))
        if self._hwnd:
            self._apply_at()

    def show(self, items: list[str], index: int) -> None:
        """填项、高亮第 index 个、露脸。位置沿用 `move` 记下的那格。"""
        if not items or self._at is None:
            self.hide()
            return
        if not self._hwnd:
            self._build()
        self._apply_at()
        if tuple(items) != self._items:
            self._items = tuple(items)
            _user32.SendMessageW(self._list, LB_RESETCONTENT, 0, 0)
            for name in items:
                buffer = ctypes.create_unicode_buffer("/" + name)
                _user32.SendMessageW(
                    self._list, LB_ADDSTRING, 0,
                    ctypes.cast(buffer, ctypes.c_void_p).value,
                )
            self._selected = -1
        self.select(index)
        if not _user32.IsWindowVisible(self._hwnd):
            _user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)

    def select(self, index: int) -> None:
        """高亮第 index 条；`-1` 是"一条都不选"。

        条每帧都会带着同一个 index 来一次：和现有选中一致就一个字不发。
        不然每帧一条 `LB_SETCURSEL`，列表跟着重画，点中的行也会被拨回去。
        """
        if index == self._selected:
            return
        self._selected = index
        if self._list:
            wparam = index if index >= 0 else ctypes.c_size_t(-1).value
            _user32.SendMessageW(self._list, LB_SETCURSEL, wparam, 0)

    def hide(self) -> None:
        if self._hwnd:
            _user32.ShowWindow(self._hwnd, SW_HIDE)

    def close(self) -> None:
        hwnd, self._hwnd = self._hwnd, 0
        self._list = 0
        self._list_old = 0
        if hwnd:
            _user32.DestroyWindow(hwnd)
        for brush in (self._bg, self._field, self._selected_bg):
            if brush:
                _gdi32.DeleteObject(brush)
        self._bg = self._field = self._selected_bg = 0
        if self._frame_pen:
            _gdi32.DeleteObject(self._frame_pen)
            self._frame_pen = 0
        if self._font:
            _gdi32.DeleteObject(self._font)
            self._font = 0

    # ---------- 内部 ----------

    def _apply_at(self) -> None:
        if self._hwnd and self._at is not None:
            x, y, w, h = self._at
            _user32.SetWindowPos(self._hwnd, None, x, y, w, h,
                                 SWP_NOZORDER | SWP_NOACTIVATE)
            self._round_corners()

    def _build(self) -> None:
        _ensure_class()
        x, y, w, h = self._at  # type: ignore[misc]
        self._hwnd = _user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CLASS_NAME, "命令候选", WS_POPUP,
            x, y, w, h, None, None, _kernel32.GetModuleHandleW(None), None,
        )
        if not self._hwnd:
            raise OSError(f"命令候选窗创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SetWindowLongPtrW(
            self._hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )
        self._list = _user32.CreateWindowExW(
            0, "LISTBOX", "",
            WS_CHILD | WS_VISIBLE | LBS_NOTIFY | LBS_OWNERDRAWFIXED | LBS_HASSTRINGS
            | LBS_NOINTEGRALHEIGHT,
            PAD, PAD, w - PAD * 2, h - PAD * 2,
            self._hwnd, None, _kernel32.GetModuleHandleW(None), None,
        )
        if not self._list:
            raise OSError(f"命令列表创建失败，错误码 {ctypes.get_last_error()}")
        self._list_old = _user32.SetWindowLongPtrW(
            self._list, GWLP_WNDPROC, ctypes.cast(self._list_proc, ctypes.c_void_p)
        )
        _user32.SendMessageW(self._list, WM_SETFONT, self._font, 1)
        _user32.SendMessageW(self._list, LB_SETITEMHEIGHT, 0, ROW_H)
        self._round_corners()

    def _round_corners(self) -> None:
        """候选窗裁成圆角：系统 LISTBOX 的直角边会露出来。"""
        if not self._hwnd or self._at is None:
            return
        w, h = self._at[2], self._at[3]
        region = _gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 12, 12)
        _user32.SetWindowRgn(self._hwnd, region, True)

    def _list_wndproc(self, hwnd, msg, wparam, lparam):
        """列表自己接"松开鼠标"：点行即执行，不用先按方向键再回车。

        不能只靠 LBN_SELCHANGE——点一条本来就选中的行，系统什么通知都不发，
        而那一下正是老师最想点的（眼睛看见哪条就点哪条）。
        """
        if msg == WM_LBUTTONUP and self.on_pick is not None:
            rect = wt.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            x = ctypes.c_short(int(lparam) & 0xFFFF).value
            y = ctypes.c_short((int(lparam) >> 16) & 0xFFFF).value
            index = int(_user32.SendMessageW(hwnd, LB_GETCURSEL, 0, 0))
            inside = rect.left <= x < rect.right and rect.top <= y < rect.bottom
            if inside and 0 <= index < len(self._items):
                self.on_pick(index)
                return 0
        return _user32.CallWindowProcW(self._list_old, hwnd, msg, wparam, lparam)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            rect = wt.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            _user32.FillRect(wt.HDC(int(wparam)), ctypes.byref(rect), self._bg)
            return 1
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            dc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
            if dc:
                null = _gdi32.GetStockObject(NULL_BRUSH)
                old_pen = _gdi32.SelectObject(dc, self._frame_pen)
                old_brush = _gdi32.SelectObject(dc, null)
                _gdi32.RoundRect(dc, 0, 0, self._at[2] - 1, self._at[3] - 1, 12, 12)
                _gdi32.SelectObject(dc, old_brush)
                _gdi32.SelectObject(dc, old_pen)
                _user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_COMMAND and int(wparam) >> 16 == LBN_SELCHANGE:
            # 鼠标点行时列表只把"选中变了"报给父窗。这一下要写回 bar 的状态，
            # 否则下一帧重摆位置会按旧值把它拨回去。
            self._selected = int(_user32.SendMessageW(self._list, LB_GETCURSEL, 0, 0))
            if self.on_select is not None and self._selected >= 0:
                self.on_select(self._selected)
            return 0
        if msg == WM_CTLCOLORLISTBOX:
            dc = wt.HDC(int(wparam))
            _gdi32.SetTextColor(dc, _rgb(INK))
            _gdi32.SetBkColor(dc, _rgb(FIELD))
            return self._field
        if msg == WM_DRAWITEM:
            info = ctypes.cast(lparam, ctypes.POINTER(DRAWITEMSTRUCT)).contents
            _user32.FillRect(
                info.hDC, ctypes.byref(info.rcItem), self._field
            )
            if int(info.itemState) & ODS_SELECTED:
                _user32.FillRect(
                    info.hDC, ctypes.byref(info.rcItem), self._selected_bg
                )
            length = int(_user32.SendMessageW(self._list, LB_GETTEXTLEN, int(info.itemID), 0))
            buffer = ctypes.create_unicode_buffer(length + 1)
            _user32.SendMessageW(
                self._list, LB_GETTEXT, int(info.itemID),
                ctypes.cast(buffer, ctypes.c_void_p).value,
            )
            _gdi32.SetBkMode(info.hDC, 1)          # TRANSPARENT
            color = HONEY if int(info.itemState) & ODS_SELECTED else INK
            _gdi32.SetTextColor(info.hDC, _rgb(color))
            text_rect = wt.RECT(
                info.rcItem.left + TEXT_PAD, info.rcItem.top,
                info.rcItem.right - TEXT_PAD, info.rcItem.bottom,
            )
            _user32.DrawTextW(
                info.hDC, buffer.value, length, ctypes.byref(text_rect),
                DT_LEFT | DT_VCENTER | DT_SINGLELINE,
            )
            return 1
        if msg == WM_DESTROY:
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)
