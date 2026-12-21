"""设置窗：全部用 Windows 自带控件拼起来。

## 为什么改成原生控件

以前这一页是"一笔一笔画"的：开关、滑杆、按钮、页签、形象卡片、整页文字
全自己画，每个控件的悬停、按下、焦点、重画时机都得自己想到，漏一个就是
一个 bug（下拉卡顿、开关状态不同步、说明不刷新，都属于这一类）。整页
560×660 重画一次约 6ms，压在桌宠动画同一个线程上就是"卡一下"。

现在只留三件事：摆位置、读值、写值。开关是 `BS_AUTOCHECKBOX`，滑杆是
`msctls_trackbar32`，页签是 `SysTabControl32`，按钮是 `BUTTON`，形象列表是
`LISTBOX`。这些控件的行为由系统负责，我们不再画任何东西。

**唯一还在自己画的**是形象预览图（要显示图片，没有对应控件）。它只在
"换形象"时画一张，不参与交互循环。

## 外观（读我，这是这次改造的真实代价）

按你的要求走**纯系统外观**：底色、字色、控件全用系统主题色，没有任何
自定义配色或圆角卡片。这样最稳，也不会出现"圆角框里套方框"的双层边。

## 不阻塞主循环

窗口建在同一个线程里，桌宠那边的消息循环会把本线程所有窗口的消息一并
分发，所以设置开着的时候小人照样呼吸、照样眨眼。

## 按住说话的键

不再是下拉框挑一个：点一下录制框，直接在键盘上按想用的键，键码当场记下。
放映时会被 PowerPoint 占用的键（字母、空格、方向键等）仍然允许录，但会把
冲突写在框下面——老师比自己更清楚那台电脑装的是 PowerPoint 还是 WPS。
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes as wt
from typing import Any, ClassVar

from . import gdiplus
from .avatar.window import WNDPROC, screen_size, window_is_above
from .config import (
    MOD_VKS,
    PERSONA_LIMIT,
    Settings,
    data_dir,
    data_location_notice,
    format_hotkey,
    hotkey_label,
    hotkey_warning,
    parse_hotkey,
    profile_for,
    read_settings,
    to_disk,
    to_profiles,
    write_settings,
)
from .models import (
    ASR,
    EMBED,
    LLM,
    TTS,
    VISION,
    Voice,
    default_model,
    embed_platform,
    options,
    platforms,
    resolve_model,
    supports,
    voices_for,
)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)

# ---------- Win32 常量 ----------

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_OVERLAPPED = 0x00000000
WS_TABSTOP = 0x00010000
WS_BORDER = 0x00800000
WS_VSCROLL = 0x00200000
WS_CLIPCHILDREN = 0x02000000
ES_AUTOHSCROLL = 0x0080
ES_MULTILINE = 0x0004
ES_AUTOVSCROLL = 0x0040
ES_WANTRETURN = 0x1000
ES_READONLY = 0x0800

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_SETFONT = 0x0030
WM_COMMAND = 0x0111
WM_NOTIFY = 0x004E
WM_HSCROLL = 0x0114
WM_KILLFOCUS = 0x0008
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_CTLCOLORBTN = 0x0135
WM_CTLCOLORSTATIC = 0x0138
WM_TIMER = 0x0113

EM_SETCUEBANNER = 0x1501
EM_SETLIMITTEXT = 0x00C5
EM_SETMARGINS = 0x00D3
EC_LEFTMARGIN = 0x0001
EC_RIGHTMARGIN = 0x0002
BM_SETCHECK = 0x00F1
BM_GETCHECK = 0x00F0
BST_CHECKED = 1
BS_PUSHBUTTON = 0x0000
BS_DEFPUSHBUTTON = 0x0001
BS_AUTOCHECKBOX = 0x0003
BS_GROUPBOX = 0x0007
SS_LEFT = 0x0000
SS_ENDELLIPSIS = 0x00004000

CBS_DROPDOWNLIST = 0x0003
CBS_AUTOHSCROLL = 0x0040
CBS_NOINTEGRALHEIGHT = 0x0400
CB_ADDSTRING = 0x0143
CB_RESETCONTENT = 0x014B
CB_SETCURSEL = 0x014E
CB_GETCURSEL = 0x0147
CB_SETMINVISIBLE = 0x1701
CBN_SELCHANGE = 1
CBN_CLOSEUP = 8
BN_CLICKED = 0
EN_CHANGE = 0x0300

LBS_NOTIFY = 0x0001
LBS_HASSTRINGS = 0x0040
LBS_NOINTEGRALHEIGHT = 0x0100
LB_ADDSTRING = 0x0180
LB_RESETCONTENT = 0x0184
LB_SETCURSEL = 0x0186
LB_GETCURSEL = 0x0188
LBN_SELCHANGE = 1

TBM_GETPOS = 0x0400
TBM_SETPOS = 0x0405
TBM_SETRANGE = 0x0406
TBM_SETTICFREQ = 0x0414
TBS_HORZ = 0x0000
TBS_AUTOTICKS = 0x0008

TCM_INSERTITEMW = 0x133E
TCM_GETCURSEL = 0x130B
TCM_SETCURSEL = 0x130C
TCM_ADJUSTRECT = 0x1328
TCIF_TEXT = 0x0001
# 页签的通知码是负数（TCN_FIRST=-550，TCN_SELCHANGE=-551），不是 1。
TCN_SELCHANGE = 0xFFFFFDD9

ICC_BAR_CLASSES = 0x00000004
ICC_TAB_CLASSES = 0x00000008

SW_HIDE = 0
SW_SHOW = 5
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
MONITOR_DEFAULTTONEAREST = 2
IDC_ARROW = 32512
DT_LEFT = 0x0000
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_NOPREFIX = 0x0800
SRCCOPY = 0x00CC0020
PS_SOLID = 0
TRANSPARENT = 1
FW_NORMAL = 400
FW_SEMIBOLD = 600
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5
NULL_BRUSH = 5
NULL_PEN = 8
DIB_RGB_COLORS = 0
BI_RGB = 0
COLOR_WINDOWTEXT = 8
COLOR_WINDOW = 5
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PROCESSKEY = 0xE5
TIMER_POLL = 1
GWLP_WNDPROC = -4

CLASS_NAME = "DigitalHumanSettingsV2"
PREVIEW_CLASS = "DigitalHumanAvatarPreview"

DIALOG_W = 560
DIALOG_H = 660

# 控件坐标全部写在下面这张"页"的布局里：逻辑像素（96dpi），创建时按窗口
# DPI 换算。改位置只改这里，不会再出现"创建一处、绘制另一处"。
TAB_X, TAB_Y, TAB_W, TAB_H = 14, 14, 532, 588
FOOT_Y = 610

ID_KEY = 101
ID_AVATAR = 102
ID_HOTKEY = 104
ID_HOTKEY_ARM = 107
ID_STORAGE = 109
ID_SAVE = 105
ID_CANCEL = 106
ID_VOLUME = 108
ID_LLM_MODEL = 110
ID_TABS = 113
ID_VOICE = 114
ID_RATE = 115
ID_DEEP = 116
ID_STRICT = 121
ID_IMAGE_SCAN = 122
ID_VISION_MODEL = 123
ID_ASR_MODEL = 124
ID_TTS_MODEL = 125
ID_PLATFORM = 126
ID_PERSONA = 127
ID_CLEAR_KEY = 128
ID_IMPORT_AVATAR = 129
ID_SOUND = 130
ID_VOICE_PLATFORM = 131
ID_VOICE_KEY = 132
ID_VOICE_CLEAR = 133
ID_EMBED_MODEL = 134


def _rate_to_slider(rate: float) -> int:
    """语速 0.8~1.2 折进滑杆的 0~100：50 就是 1.0 倍。"""
    return round(max(0.8, min(1.2, float(rate))) * 250 - 200)


def _slider_to_rate(value: int) -> float:
    return round(max(0.8, min(1.2, 0.8 + max(0, min(100, int(value))) / 250)), 2)


# ---------- 结构体 ----------


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL), ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_ubyte * 32),
    ]


class COMBOBOXINFO(ctypes.Structure):
    """原生下拉框的内部句柄：要拿它里面的 EDIT 才拦得住 Tab 和回车。"""

    _fields_ = [
        ("cbSize", wt.DWORD), ("rcItem", wt.RECT), ("rcButton", wt.RECT),
        ("stateButton", wt.DWORD), ("hwndCombo", wt.HWND),
        ("hwndItem", wt.HWND), ("hwndList", wt.HWND),
    ]


class INITCOMMONCONTROLSEX(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("dwICC", wt.DWORD)]


class TCITEMW(ctypes.Structure):
    _fields_ = [
        ("mask", wt.UINT), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
        ("pszText", wt.LPWSTR), ("cchTextMax", ctypes.c_int),
        ("iImage", ctypes.c_int), ("lParam", wt.LPARAM),
    ]


class NMHDR(ctypes.Structure):
    """64 位上 idFrom 是 UINT_PTR（8 字节）：写成 UINT 会把通知码读错位。"""

    _fields_ = [
        ("hwndFrom", wt.HWND), ("idFrom", ctypes.c_size_t), ("code", wt.UINT),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class _MONITORINFO(ctypes.Structure):
    """`GetMonitorInfoW` 要的结构，只用 `rcWork`（去掉任务栏的可用区域）。"""

    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


# ---------- 函数原型 ----------

_kernel32.GetModuleHandleW.restype = wt.HINSTANCE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]

_user32.CreateWindowExW.restype = wt.HWND
_user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.CallWindowProcW.restype = ctypes.c_ssize_t
_user32.CallWindowProcW.argtypes = [
    ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
_user32.GetWindowLongPtrW.restype = ctypes.c_void_p
_user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.GetComboBoxInfo.restype = wt.BOOL
_user32.GetComboBoxInfo.argtypes = [wt.HWND, ctypes.POINTER(COMBOBOXINFO)]
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.GetParent.restype = wt.HWND
_user32.GetParent.argtypes = [wt.HWND]
_user32.EnableWindow.restype = wt.BOOL
_user32.EnableWindow.argtypes = [wt.HWND, wt.BOOL]
_user32.IsWindowEnabled.restype = wt.BOOL
_user32.IsWindowEnabled.argtypes = [wt.HWND]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.SetFocus.argtypes = [wt.HWND]
_user32.GetFocus.restype = wt.HWND
_user32.SetCursor.restype = wt.HANDLE
_user32.SetCursor.argtypes = [wt.HANDLE]
_user32.LoadCursorW.restype = wt.HANDLE
_user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.SetTimer.restype = ctypes.c_size_t
_user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
_user32.KillTimer.restype = wt.BOOL
_user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
_user32.InvalidateRect.restype = wt.BOOL
_user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
_user32.UpdateWindow.argtypes = [wt.HWND]
_user32.GetClientRect.restype = wt.BOOL
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.FillRect.restype = ctypes.c_int
_user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
_user32.BeginPaint.restype = wt.HDC
_user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.EndPaint.restype = wt.BOOL
_user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.DrawTextW.restype = ctypes.c_int
_user32.DrawTextW.argtypes = [
    wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT,
]
_user32.GetDpiForWindow.restype = wt.UINT
_user32.GetDpiForWindow.argtypes = [wt.HWND]
_user32.MonitorFromWindow.restype = wt.HANDLE
_user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
_user32.GetMonitorInfoW.restype = wt.BOOL
_user32.GetMonitorInfoW.argtypes = [
    wt.HANDLE, ctypes.POINTER(_MONITORINFO),
]
_user32.AdjustWindowRectEx.restype = wt.BOOL
_user32.AdjustWindowRectEx.argtypes = [
    ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL, wt.DWORD,
]
_user32.GetSysColor.restype = wt.DWORD
_user32.GetSysColor.argtypes = [ctypes.c_int]
_user32.GetSysColorBrush.restype = wt.HBRUSH
_user32.GetSysColorBrush.argtypes = [ctypes.c_int]
_comctl32.InitCommonControlsEx.restype = wt.BOOL
_comctl32.InitCommonControlsEx.argtypes = [
    ctypes.POINTER(INITCOMMONCONTROLSEX),
]
_user32.SetWindowPos.restype = wt.BOOL
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.UINT,
]

_gdi32.GetStockObject.restype = wt.HGDIOBJ
_gdi32.GetStockObject.argtypes = [ctypes.c_int]
_gdi32.CreateSolidBrush.restype = wt.HGDIOBJ
_gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
_gdi32.CreatePen.restype = wt.HGDIOBJ
_gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.DeleteObject.restype = wt.BOOL
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi32.RoundRect.restype = wt.BOOL
_gdi32.RoundRect.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int,
]
_gdi32.Ellipse.restype = wt.BOOL
_gdi32.Ellipse.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
_gdi32.SetBkMode.restype = ctypes.c_int
_gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
_gdi32.SetTextColor.restype = wt.COLORREF
_gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
_gdi32.SetBkColor.restype = wt.COLORREF
_gdi32.SetBkColor.argtypes = [wt.HDC, wt.COLORREF]
_gdi32.CreateFontW.restype = wt.HFONT
_gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.DWORD, wt.LPCWSTR,
]
_gdi32.SetDIBitsToDevice.restype = ctypes.c_int
_gdi32.SetDIBitsToDevice.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD, wt.DWORD,
    ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT,
    ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wt.UINT,
]
# 下面四个只有 ask_ui 的双缓冲还在用（`_run_paint`）
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
_gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.BitBlt.restype = wt.BOOL
_gdi32.BitBlt.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
]
_gdi32.DeleteDC.restype = wt.BOOL
_gdi32.DeleteDC.argtypes = [wt.HDC]


# ---------- 画图小工具（只有形象预览还在用；ask_ui 也借这几个函数）----------


def _rgb(color: tuple[int, int, int]) -> int:
    return color[0] | (color[1] << 8) | (color[2] << 16)


def _fill(dc, x: int, y: int, w: int, h: int, color: tuple[int, int, int]) -> None:
    brush = _gdi32.CreateSolidBrush(_rgb(color))
    rect = wt.RECT(x, y, x + w, y + h)
    _user32.FillRect(dc, ctypes.byref(rect), brush)
    _gdi32.DeleteObject(brush)


def _round(dc, x: int, y: int, w: int, h: int, radius: int,
           fill: tuple[int, int, int] | None = None,
           border: tuple[int, int, int] | None = None,
           width: int = 1) -> None:
    """圆角矩形。走 GDI+ 抗锯齿——GDI 的 RoundRect 是硬边，圆角全是台阶。

    GDI+ 万一不可用（老系统 / 代理 DLL 异常）就退回 GDI 硬边，难看但界面不会空白。
    """
    if fill is None and border is None:
        return
    if gdiplus.round_rect(dc, x, y, w, h, radius, fill, border, width):
        return
    if fill is None:
        brush = _gdi32.GetStockObject(NULL_BRUSH)
    else:
        brush = _gdi32.CreateSolidBrush(_rgb(fill))
    if border is None:
        pen = _gdi32.GetStockObject(NULL_PEN)
    else:
        pen = _gdi32.CreatePen(PS_SOLID, width, _rgb(border))
    old_brush = _gdi32.SelectObject(dc, brush)
    old_pen = _gdi32.SelectObject(dc, pen)
    _gdi32.RoundRect(dc, x, y, x + w, y + h, radius * 2, radius * 2)
    _gdi32.SelectObject(dc, old_brush)
    _gdi32.SelectObject(dc, old_pen)
    if fill is not None:
        _gdi32.DeleteObject(brush)
    if border is not None:
        _gdi32.DeleteObject(pen)


def _circle(dc, cx: int, cy: int, radius: int,
            fill: tuple[int, int, int] | None = None,
            border: tuple[int, int, int] | None = None,
            width: int = 1) -> None:
    """实心/空心圆。同样走 GDI+；圆是最藏不住锯齿的形状。"""
    if fill is None and border is None:
        return
    if gdiplus.circle(dc, cx, cy, radius, fill, border, width):
        return
    if fill is None:
        brush = _gdi32.GetStockObject(NULL_BRUSH)
    else:
        brush = _gdi32.CreateSolidBrush(_rgb(fill))
    if border is None:
        pen = _gdi32.GetStockObject(NULL_PEN)
    else:
        pen = _gdi32.CreatePen(PS_SOLID, width, _rgb(border))
    old_brush = _gdi32.SelectObject(dc, brush)
    old_pen = _gdi32.SelectObject(dc, pen)
    _gdi32.Ellipse(dc, cx - radius, cy - radius, cx + radius, cy + radius)
    _gdi32.SelectObject(dc, old_brush)
    _gdi32.SelectObject(dc, old_pen)
    if fill is not None:
        _gdi32.DeleteObject(brush)
    if border is not None:
        _gdi32.DeleteObject(pen)


def _text(dc, text: str, x: int, y: int, w: int, h: int, font: int,
          color: tuple[int, int, int], align: int = DT_LEFT,
          flags: int = DT_SINGLELINE | DT_VCENTER) -> None:
    old = _gdi32.SelectObject(dc, font)
    _gdi32.SetBkMode(dc, TRANSPARENT)
    _gdi32.SetTextColor(dc, _rgb(color))
    rect = wt.RECT(x, y, x + w, y + h)
    _user32.DrawTextW(dc, text, -1, ctypes.byref(rect), align | flags | DT_NOPREFIX)
    _gdi32.SelectObject(dc, old)


def _blit_rgb(dc, image, x: int, y: int) -> None:
    """把一张 PIL RGB 图贴到设备上下文上（形象预览用）。"""
    width, height = image.size
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height                      # 负数＝自上而下，和 PIL 一致
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = BI_RGB
    info = BITMAPINFO()
    info.bmiHeader = header
    data = image.tobytes("raw", "BGRX")
    buffer = ctypes.create_string_buffer(data)
    _gdi32.SetDIBitsToDevice(
        dc, x, y, width, height, 0, 0, 0, height,
        ctypes.cast(buffer, ctypes.c_void_p), ctypes.byref(info), DIB_RGB_COLORS,
    )


def _run_paint(hwnd: int, painter) -> None:
    """双缓冲：先画到内存位图，再一次性贴上去，拖动时不会闪。"""
    ps = PAINTSTRUCT()
    hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
    rect = wt.RECT()
    _user32.GetClientRect(hwnd, ctypes.byref(rect))
    width, height = max(rect.right, 1), max(rect.bottom, 1)
    mem = _gdi32.CreateCompatibleDC(hdc)
    bitmap = _gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = _gdi32.SelectObject(mem, bitmap)
    painter(mem, width, height)
    _gdi32.BitBlt(hdc, 0, 0, width, height, mem, 0, 0, SRCCOPY)
    _gdi32.SelectObject(mem, old)
    _gdi32.DeleteObject(bitmap)
    _gdi32.DeleteDC(mem)
    _user32.EndPaint(hwnd, ctypes.byref(ps))


def _text_of(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buffer, 512)
    return buffer.value


def _keys_on_disk() -> dict[str, str]:
    """盘上按平台分槽的 Key 原样取回：保存时只改当前那一格，别把别家的抹掉。"""
    raw = read_settings().get("provider_keys")
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): str(value).strip()
        for name, value in raw.items()
        if str(value).strip()
    }


# ---------- 窗口类 ----------

_classes_done = False


def _default_proc(hwnd, msg, wparam, lparam):
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# 窗口类全进程只注册一次，类上的过程必须活到进程结束。实例自己的过程在建窗
# 之后用 SetWindowLongPtrW 换上；绑在类上会让第二个窗的消息灌进第一个实例。
_DEFAULT_PROC = WNDPROC(_default_proc)


def _ensure_classes() -> None:
    global _classes_done
    if _classes_done:
        return
    controls = INITCOMMONCONTROLSEX(
        ctypes.sizeof(INITCOMMONCONTROLSEX), ICC_BAR_CLASSES | ICC_TAB_CLASSES
    )
    _comctl32.InitCommonControlsEx(ctypes.byref(controls))

    instance = _kernel32.GetModuleHandleW(None)
    arrow = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
    for name in (CLASS_NAME, PREVIEW_CLASS):
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(_DEFAULT_PROC, ctypes.c_void_p)
        wc.hInstance = instance
        wc.hCursor = arrow
        wc.hbrBackground = None
        wc.lpszClassName = name
        if not _user32.RegisterClassW(ctypes.byref(wc)):
            error = ctypes.get_last_error()
            if error != 1410:                     # 1410 = 已经注册过
                raise OSError(f"设置窗注册失败，错误码 {error}")
    _classes_done = True


def _route_keys(dialog: SettingsDialog, hwnd: int, multiline: bool = False,
                enter_saves: bool = True) -> None:
    """给原生控件补上 Tab / Esc / 回车。

    原生控件自己不会在普通窗口里"Tab 换焦点"（对话框管理器才管这件事），
    所以这里只补这三个键，其余一律交还原生过程——不多管一件事。
    """
    old = _user32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)

    def proc(h, msg, wparam, lparam):
        if msg == WM_KEYDOWN:
            vk = int(wparam)
            if vk == VK_TAB:
                shift = bool(_user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                dialog.focus_next(h, shift)
                return 0
            if vk == VK_ESCAPE:
                dialog.close()
                return 0
            if vk == VK_RETURN and enter_saves and not multiline:
                dialog._save()
                return 0
        if msg == WM_CHAR:
            blocked = {VK_TAB, VK_ESCAPE}
            if not multiline:
                blocked.add(VK_RETURN)      # 多行框里回车该换行，不该直接存盘
            if int(wparam) in blocked:
                return 0
        return _user32.CallWindowProcW(old, h, msg, wparam, lparam)

    keep = WNDPROC(proc)
    dialog._procs.append(keep)
    _user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(keep, ctypes.c_void_p))


# ---------- 原生控件的薄包装 ----------


class _Checkbox:
    """原生勾选框。`checked` 直接读写系统状态，不再自己记一份。"""

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int,
                 ident: int, text: str, checked: bool = False) -> None:
        self.dialog = dialog
        self.hwnd = dialog._native(
            "BUTTON", text, x, y, w, h, ident,
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX,
            focusable=True,
        )
        self.checked = checked
        _route_keys(dialog, self.hwnd)

    @property
    def checked(self) -> bool:
        return bool(_user32.SendMessageW(self.hwnd, BM_GETCHECK, 0, 0))

    @checked.setter
    def checked(self, value: bool) -> None:
        _user32.SendMessageW(
            self.hwnd, BM_SETCHECK, BST_CHECKED if value else 0, 0
        )


class _Slider:
    """原生滑杆。位置全交给系统，拖到哪就读哪。"""

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int,
                 ident: int, value: int) -> None:
        self.dialog = dialog
        self.hwnd = dialog._native(
            "msctls_trackbar32", "", x, y, w, h, ident,
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | TBS_HORZ | TBS_AUTOTICKS,
            focusable=True,
        )
        _user32.SendMessageW(self.hwnd, TBM_SETRANGE, 1, 100 << 16)
        _user32.SendMessageW(self.hwnd, TBM_SETTICFREQ, 10, 0)
        self.value = value
        dialog._sliders.append(self)
        _route_keys(dialog, self.hwnd)

    @property
    def value(self) -> int:
        return int(_user32.SendMessageW(self.hwnd, TBM_GETPOS, 0, 0))

    @value.setter
    def value(self, value: int) -> None:
        _user32.SendMessageW(
            self.hwnd, TBM_SETPOS, 1, max(0, min(100, int(value)))
        )


class _Combo:
    """原生下拉框：展开、滚动、键盘、输入法都交给系统。

    `items` 和 `value` 只是把"显示文字 ↔ 值"对上号，不参与绘制。
    """

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int,
                 ident: int, items: list[str], current: str = "",
                 rows_limit: int = 8) -> None:
        self.dialog = dialog
        self.items = list(items)
        style = (
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL
            | CBS_DROPDOWNLIST
            | CBS_AUTOHSCROLL | CBS_NOINTEGRALHEIGHT
        )
        rows = min(rows_limit, max(1, len(self.items)))
        self.hwnd = dialog._native(
            "COMBOBOX", "", x, y, w, h + 20 * rows, ident, style, focusable=True,
        )
        for item in self.items:
            self.add(item)
        _user32.SendMessageW(self.hwnd, CB_SETMINVISIBLE, rows, 0)
        self.set_value(current)
        _route_keys(dialog, self.hwnd)
        info = COMBOBOXINFO()
        info.cbSize = ctypes.sizeof(COMBOBOXINFO)
        if _user32.GetComboBoxInfo(self.hwnd, ctypes.byref(info)) and info.hwndItem:
            _route_keys(dialog, info.hwndItem)

    def add(self, text: str) -> None:
        buffer = ctypes.create_unicode_buffer(text)
        _user32.SendMessageW(
            self.hwnd, CB_ADDSTRING, 0, ctypes.cast(buffer, ctypes.c_void_p).value
        )

    def set_items(self, items: list[str], current: str = "") -> None:
        """整批换选项；换平台时型号下拉跟着换，选中值按新清单重挑。"""
        _user32.SendMessageW(self.hwnd, CB_RESETCONTENT, 0, 0)
        self.items = list(items)
        for item in self.items:
            self.add(item)
        self.set_value(current)

    @property
    def value(self) -> str:
        """当前选中的那一项；下拉框只选不填，没有"框里的原文"这回事。"""
        index = int(_user32.SendMessageW(self.hwnd, CB_GETCURSEL, 0, 0))
        return self.items[index] if 0 <= index < len(self.items) else ""

    def set_value(self, text: str) -> None:
        for index, item in enumerate(self.items):
            if item == text:
                _user32.SendMessageW(self.hwnd, CB_SETCURSEL, index, 0)
                return


class _VoiceCombo(_Combo):
    """音色下拉：清单跟着"嘴"的平台走，换一家就整批换。"""

    def __init__(self, dialog, x, y, w, h, ident, voice_id: str = "",
                 voices: tuple[Voice, ...] = ()) -> None:
        self.voices = tuple(voices)
        labels = [f"{voice.name} · {voice.trait}" for voice in self.voices]
        index = _current_index([voice.id for voice in self.voices], voice_id)
        super().__init__(
            dialog, x, y, w, h, ident, labels,
            labels[index] if labels else "",
        )

    def set_voices(self, voices: tuple[Voice, ...], voice_id: str = "") -> None:
        """换平台：整批换音色清单；旧 id 不在这家就落回第一个。"""
        self.voices = tuple(voices)
        labels = [f"{voice.name} · {voice.trait}" for voice in self.voices]
        index = _current_index([voice.id for voice in self.voices], voice_id)
        self.set_items(labels, labels[index] if labels else "")

    @property
    def selected_id(self) -> str:
        index = int(_user32.SendMessageW(self.hwnd, CB_GETCURSEL, 0, 0))
        return self.voices[index].id if 0 <= index < len(self.voices) else ""

    @property
    def selected(self) -> Voice | None:
        index = int(_user32.SendMessageW(self.hwnd, CB_GETCURSEL, 0, 0))
        return self.voices[index] if 0 <= index < len(self.voices) else None

    def set_selected_id(self, voice_id: str) -> None:
        """换形象时直接选到它那套音色，不算老师手动挑。"""
        index = _current_index([voice.id for voice in self.voices], voice_id)
        if 0 <= index < len(self.items):
            _user32.SendMessageW(self.hwnd, CB_SETCURSEL, index, 0)


class _Preview:
    """形象预览：唯一的例外，换人时画一张静态图，不参与交互。"""

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int) -> None:
        self.dialog = dialog
        self.hwnd = dialog._native(
            PREVIEW_CLASS, "", x, y, w, h, 0, WS_CHILD | WS_VISIBLE,
        )
        self._image = None
        self._cache: dict[tuple[str, int, int], Any] = {}
        self._proc = WNDPROC(self._wndproc)
        dialog._procs.append(self._proc)
        _user32.SetWindowLongPtrW(
            self.hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )

    def show(self, folder: str) -> None:
        rect = wt.RECT()
        _user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        width, height = max(rect.right, 1), max(rect.bottom, 1)
        self._image = self._load(folder, width, height)
        _user32.InvalidateRect(self.hwnd, None, True)

    def clear(self) -> None:
        self._cache.clear()
        self._image = None

    def _load(self, folder: str, width: int, height: int):
        key = (folder, width, height)
        if key in self._cache:
            return self._cache[key]
        image = None
        if folder:
            try:
                from PIL import Image

                from .avatar.library import avatar_dir
                from .avatar.pack import FRAMES, read_spec

                # 不再猜 idle-0.webp：按清单里 idle 的第一帧取，和桌宠同一套解析
                root = avatar_dir(folder)
                first = read_spec(root)["states"]["idle"][0]
                path = root / FRAMES / first
                with Image.open(path) as handle:
                    source = handle.convert("RGBA")
                    source.thumbnail(
                        (width, height),
                        getattr(Image, "Resampling", Image).LANCZOS,
                    )
                    canvas = Image.new("RGB", (width, height), (255, 255, 255))
                    canvas.paste(
                        source,
                        ((width - source.width) // 2, height - source.height),
                        source,
                    )
                    image = canvas
            except Exception:  # noqa: BLE001 — 缩略图读不出来就空着，不能让设置窗崩掉
                image = None
        self._cache[key] = image
        return image

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            dc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
            rect = wt.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            width, height = max(rect.right, 1), max(rect.bottom, 1)
            _fill(dc, 0, 0, width, height, (255, 255, 255))
            if self._image is not None:
                _blit_rgb(dc, self._image, 0, 0)
            _user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


class _AvatarPicker:
    """原生列表 + 一张预览图：选中一行＝换成这个形象。

    以前是一排自绘卡片，现在列表本身就是控件——选择、滚动、焦点都由系统管。
    """

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int,
                 ident: int, items: list[tuple[str, str]], selected: int) -> None:
        self.dialog = dialog
        self.items = list(items) or [("", "默认")]
        self.selected = max(0, min(selected, len(self.items) - 1))
        style = (
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | WS_BORDER
            | LBS_NOTIFY | LBS_HASSTRINGS | LBS_NOINTEGRALHEIGHT
        )
        self.hwnd = dialog._native(
            "LISTBOX", "", x, y, w, h, ident, style, focusable=True,
        )
        self._fill()
        self.preview = _Preview(dialog, x + w + 18, y, 180, h)
        self.preview.show(self.selected_id)
        _route_keys(dialog, self.hwnd)

    def _fill(self) -> None:
        _user32.SendMessageW(self.hwnd, LB_RESETCONTENT, 0, 0)
        for _folder, name in self.items:
            buffer = ctypes.create_unicode_buffer(name)
            _user32.SendMessageW(
                self.hwnd, LB_ADDSTRING, 0,
                ctypes.cast(buffer, ctypes.c_void_p).value,
            )
        _user32.SendMessageW(self.hwnd, LB_SETCURSEL, self.selected, 0)

    def reload(self, items: list[tuple[str, str]], selected: int) -> None:
        """导入新包后整表换掉：选中新的那个，并把预览缓存丢掉重读。"""
        self.items = list(items) or [("", "默认")]
        self.selected = max(0, min(selected, len(self.items) - 1))
        self._fill()
        self.preview.clear()
        self.preview.show(self.selected_id)
        self.dialog._on_avatar_changed()

    @property
    def selected_id(self) -> str:
        return self.items[self.selected][0]

    def select(self, index: int) -> None:
        """真的换了形象才整套换声音：点已选中的那行只是一次确认，不该重置。"""
        if index < 0 or index >= len(self.items) or index == self.selected:
            return
        self.selected = index
        _user32.SendMessageW(self.hwnd, LB_SETCURSEL, index, 0)
        self.preview.show(self.selected_id)
        self.dialog._on_avatar_changed()

    def _on_notify(self) -> None:
        index = int(_user32.SendMessageW(self.hwnd, LB_GETCURSEL, 0, 0))
        self.select(index)


class _HotkeyBox:
    """按键录制：点一下，然后直接按键盘。

    用一个只读 EDIT 显示当前键，按键消息在它的过程里拦下来——这是整个设置页
    唯一必须自己写的交互，其余都交给系统。
    """

    STANDALONE_MODIFIERS: ClassVar[set[int]] = {0xA3, 0xA5}
    BLOCKED: ClassVar[set[int]] = {0x13, 0x14, 0x2C, 0x5B, 0x5C, 0x5D, 0x90, 0x91}
    MODIFIER_NAMES: ClassVar[dict[int, str]] = {
        0xA0: "左 Shift", 0xA1: "右 Shift", 0xA2: "左 Ctrl",
        0xA3: "右 Ctrl", 0xA4: "左 Alt", 0xA5: "右 Alt",
    }
    # 轮询范围：功能键、字母数字、标点、修饰键。不含鼠标键和 VK_PROCESSKEY。
    POLL_KEYS = tuple(
        list(range(0x08, 0x92)) + list(range(0xA0, 0xA6)) + list(range(0xBA, 0xE3))
    )

    def __init__(self, dialog: SettingsDialog, x: int, y: int, w: int, h: int,
                 ident: int, spec: tuple[int, frozenset[str]] | None) -> None:
        self.dialog = dialog
        self.spec = spec
        self.recording = False
        self._pending_mod = 0
        self._baseline: set[int] = set()
        self.hwnd = dialog._native(
            "EDIT", self.label, x, y, w, h, ident,
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_BORDER | ES_READONLY
            | ES_AUTOHSCROLL,
            focusable=True,
        )
        # 系统 EDIT 的消息必须还给系统自己的过程（CallWindowProc），
        # 不能交给 DefWindowProc——后者不认识 EDIT 的绘制消息，框会整块空白。
        self._old = _user32.GetWindowLongPtrW(self.hwnd, GWLP_WNDPROC)
        self._proc = WNDPROC(self._wndproc)
        dialog._procs.append(self._proc)
        _user32.SetWindowLongPtrW(
            self.hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )

    @staticmethod
    def _down(vk: int) -> bool:
        return bool(_user32.GetAsyncKeyState(vk) & 0x8000)

    @property
    def label(self) -> str:
        if self.spec is None:
            return "未设置"
        return hotkey_label(format_hotkey(self.spec[0], self.spec[1]))

    def _show_label(self, text: str) -> None:
        _user32.SetWindowTextW(self.hwnd, text)

    def arm(self) -> None:
        self.recording = True
        self._pending_mod = 0
        self._baseline = {vk for vk in self.POLL_KEYS if self._down(vk)}
        # 中文输入法会把字母变成 VK_PROCESSKEY，消息里看不出按的是哪个键。
        # 轮询直接读物理键状态，绕开输入法；消息路径走得通时它是兜底。
        _user32.SetTimer(self.hwnd, TIMER_POLL, 20, None)
        self._show_label("请按键…")
        self.dialog._on_hotkey_armed()

    def cancel(self) -> None:
        self._stop()
        self._show_label(self.label)
        self.dialog._on_hotkey_cancelled()

    def _stop(self) -> None:
        _user32.KillTimer(self.hwnd, TIMER_POLL)
        self.recording = False
        self._pending_mod = 0

    def _mods_held(self) -> frozenset[str]:
        held: set[str] = set()
        for name, keys in MOD_VKS.items():
            if any(_user32.GetAsyncKeyState(vk) & 0x8000 for vk in keys):
                held.add(name)
        return frozenset(held)

    @staticmethod
    def _modifier(vk: int, lparam: int) -> tuple[int, str]:
        """左/右键在按键消息里都是通用码（0x11 / 0x12 / 0x10）。

        真正的左右之分在 lParam：右 Ctrl / 右 Alt 带扩展位，右 Shift 的扫描码
        是 0x36。不读这两位，录右 Ctrl 会被当成左 Ctrl，默认键就废了。
        """
        extended = bool((int(lparam) >> 24) & 0x01)
        scan = (int(lparam) >> 16) & 0xFF
        if vk in (0x11, 0xA2, 0xA3):
            right = vk == 0xA3 or (vk == 0x11 and extended)
            return (0xA3, "右 Ctrl") if right else (0xA2, "左 Ctrl")
        if vk in (0x12, 0xA4, 0xA5):
            right = vk == 0xA5 or (vk == 0x12 and extended)
            return (0xA5, "右 Alt") if right else (0xA4, "左 Alt")
        if vk in (0x10, 0xA0, 0xA1):
            right = vk == 0xA1 or (vk == 0x10 and scan == 0x36)
            return (0xA1, "右 Shift") if right else (0xA0, "左 Shift")
        return 0, ""

    def _capture(self, vk: int, mods: frozenset[str]) -> None:
        self._stop()
        self.spec = (vk, mods)
        self._show_label(self.label)
        self.dialog._on_hotkey_captured(vk, mods, hotkey_warning(vk, mods))

    def _on_focus_lost(self) -> None:
        if self.recording:
            self._stop()
            self._show_label(self.label)
            self.dialog._on_hotkey_cancelled()

    def _key(self, vk: int, lparam: int) -> int:
        shift = bool(_user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
        if not self.recording:
            if vk == VK_ESCAPE:
                self.dialog.close()
                return 0
            if vk == VK_TAB:
                self.dialog.focus_next(self.hwnd, shift)
                return 0
            if vk in (VK_RETURN, VK_SPACE):
                self.arm()
                return 0
            return 0

        if vk == VK_ESCAPE:
            self.cancel()
            return 0
        if vk == VK_TAB:
            self.cancel()
            self.dialog.focus_next(self.hwnd, shift)
            return 0
        if vk == VK_PROCESSKEY:
            # 输入法吃掉了这个键，消息里只剩 0xE5，真键交给 _poll 认
            return 0
        mod_vk, mod_name = self._modifier(vk, lparam)
        if mod_vk:
            if mod_vk in self.STANDALONE_MODIFIERS:
                # 先别急着收：用户可能还要接着按一个键组成组合键，
                # 松手时（_on_keyup）还没配上普通键才把它当单键记住。
                self._pending_mod = mod_vk
            self.dialog._on_hotkey_modifier(mod_name)
            return 0
        if vk in self.BLOCKED:
            self.dialog._on_hotkey_rejected("这个键被系统占用，换一个")
            return 0

        self._capture(vk, self._mods_held())
        return 0

    def _on_keyup(self, vk: int, lparam: int) -> None:
        mod_vk, _name = self._modifier(vk, lparam)
        key = mod_vk or vk
        if self._pending_mod and self._pending_mod == key:
            self._pending_mod = 0
            if self.recording:
                self._capture(key, frozenset())

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TIMER and int(wparam) == TIMER_POLL:
            self._poll()
            return 0
        if msg in (WM_KEYDOWN, WM_SYSKEYDOWN):
            return self._key(int(wparam), int(lparam))
        if msg in (WM_KEYUP, WM_SYSKEYUP):
            self._on_keyup(int(wparam), int(lparam))
            return 0
        if msg == WM_CHAR:
            return 0
        if msg == WM_LBUTTONDOWN:
            if not self.recording:
                self.arm()
            return 0
        if msg == WM_KILLFOCUS:
            self._on_focus_lost()
        return _user32.CallWindowProcW(
            self._old, hwnd, msg, wparam, lparam
        )

    def _poll(self) -> None:
        """轮询物理键状态。输入法把字母变成 0xE5 时，只有这条路认得出真键。"""
        if not self.recording:
            return
        now = {vk for vk in self.POLL_KEYS if self._down(vk)}
        new = now - self._baseline
        released = self._baseline - now
        self._baseline = now
        shift = 0xA0 in now or 0xA1 in now

        if VK_ESCAPE in new:
            self.cancel()
            return
        if VK_TAB in new:
            self.cancel()
            self.dialog.focus_next(self.hwnd, shift)
            return
        if self._pending_mod and self._pending_mod in released:
            self._capture(self._pending_mod, frozenset())
            return
        for vk in sorted(new):
            if vk in (0x10, 0x11, 0x12):
                continue                     # 通用修饰码，左右键会另外报上来
            if vk in self.MODIFIER_NAMES:
                if vk in self.STANDALONE_MODIFIERS:
                    self._pending_mod = vk
                self.dialog._on_hotkey_modifier(self.MODIFIER_NAMES[vk])
                continue
            if vk in self.BLOCKED:
                self.dialog._on_hotkey_rejected("这个键被系统占用，换一个")
                continue
            self._capture(vk, self._mods_held())
            return


class SettingsDialog:
    """一个原生小窗。建好之后由桌宠的消息循环顺带分发，自己不跑循环。"""

    def __init__(self, owner: int, on_save: Callable[[dict[str, Any]], None],
                 current: Settings) -> None:
        self._owner = owner
        self._on_save = on_save
        # 初值必须显示"正在运行的那份"。从盘上另推一套会打架：
        # 盘上没存形象时推到默认值，和实际跑着的不是同一个，保存就成静默改配置。
        self._current = current
        self._hwnd: int | None = None
        self._proc = WNDPROC(self._wndproc)
        self._procs: list[Any] = []
        self._scale = 1.0
        self._page = 0
        self._fonts: dict[tuple[int, int], int] = {}
        self._resources_freed = False
        self._cues: list[Any] = []
        self._sliders: list[_Slider] = []
        # 模型下拉的控件 id → 类别：下拉通知到时按 id 认领，就不必比对句柄了。
        self._combo_kinds: dict[int, str] = {}

        # (包名, 列表里显示的名字)：★ 标出"这是你导入的"
        self._avatars: list[tuple[str, str]] = []
        # 开窗时盘上那份原样存这儿（profile_for 要的正是盘上格式）：换人、刷新
        # 都只认它，不再读盘。控件初值仍只认调用方给的 _current，不从这里推。
        self._saved: dict[str, Any] = {}

        self.ctrl_key = 0
        self.ctrl_avatar = 0
        self.ctrl_voice = 0
        self.ctrl_hotkey = 0
        self.ctrl_volume = 0
        self.ctrl_platform = 0
        self.ctrl_llm_model = 0
        self.ctrl_vision_model = 0
        self.ctrl_embed_model = 0
        self.ctrl_asr_model = 0
        self.ctrl_tts_model = 0
        self.ctrl_persona = 0
        self.ctrl_voice_platform = 0
        self.ctrl_voice_key = 0

        self._hotkey_hint = ""
        self._hotkey_hint_kind = "info"
        self._hint_hwnd = 0
        self._pages: list[list[int]] = [[], [], [], []]
        self._focusables: list[list[int]] = [[], [], [], []]
        self._building = 0
        # 页内坐标的起点（页签内框左上角），建页签时才算出真值；
        # 先给 0 是为了单独造一个控件（测试、预览）时不至于没有这两个属性。
        self._ox = 0
        self._oy = 0

    # ---------- 生命周期 ----------

    @property
    def alive(self) -> bool:
        return self._hwnd is not None

    @property
    def hwnd(self) -> int:
        return self._hwnd or 0

    def _lift(self) -> None:
        """抬到置顶队列的最前面——不动位置、不抢焦点。"""
        if self._hwnd:
            _user32.SetWindowPos(
                self._hwnd, wt.HWND(-1), 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )

    def keep_on_top(self, *others: int) -> None:
        """有别的置顶窗越过去了就重新抬起来：设置开着时不能被人挡住。

        人物和语音条都是 TOPMOST，谁抬一次都能盖上来；每帧只花几次
        `GetWindow`，顺序本来就对时一次 `SetWindowPos` 都不发。
        """
        if not self._hwnd:
            return
        for other in others:
            if other and window_is_above(other, self._hwnd):
                self._lift()
                return

    def show(self) -> None:
        if self._hwnd:
            self._lift()
            _user32.SetForegroundWindow(self._hwnd)
            return
        self._resources_freed = False
        _ensure_classes()
        self._collect_choices()
        self._saved = read_settings()

        style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_CLIPCHILDREN
        # 先建个隐形窗，为的是拿到这块屏幕的真实 DPI——布局全按它缩放，
        # DPI 没读到之前连窗口该多大都算不出来。
        self._hwnd = _user32.CreateWindowExW(
            0, CLASS_NAME, "anan助教 · 设置", style,
            0, 0, DIALOG_W, DIALOG_H, self._owner, None,
            _kernel32.GetModuleHandleW(None), None,
        )
        if not self._hwnd:
            raise OSError(f"设置窗创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SetWindowLongPtrW(
            self._hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )
        dpi = _user32.GetDpiForWindow(self._hwnd)
        self._scale = dpi / 96.0

        # CreateWindowEx 要的尺寸是含标题栏和边框的，布局用的是客户区尺寸。
        # 整块窗必须装进这块屏的可用区域（不含任务栏）：系统缩放高、屏又小时，
        # 按 DPI 算出来的窗会比屏还高，底下的按钮就跑到屏幕外，看着像"被压住"。
        # 装不下就整体收一点比例重算，收到装得下为止（最多四轮，防死循环）。
        mx, my, mw, mh = _work_area(self._owner)
        for _ in range(4):
            rect = wt.RECT(0, 0, self._px(DIALOG_W), self._px(DIALOG_H))
            _expand_to_window_rect(rect, style, dpi)
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width <= mw - 16 and height <= mh - 16:
                break
            self._scale *= min((mw - 16) / width, (mh - 16) / height)
        x = max(mx, min(mx + (mw - width) // 2, mx + mw - width))
        y = max(my, min(my + (mh - height) // 2, my + mh - height))
        # 置顶：桌宠窗口本身是 TOPMOST 的，设置窗不置顶就会被那只土拨鼠压住，
        # 右半页直接看不见（真机上复现过：声音下拉框和 Key 输入框都被挡住）。
        _user32.SetWindowPos(
            self._hwnd, wt.HWND(-1), x, y, width, height, SWP_NOACTIVATE
        )
        self._build_controls()
        _user32.ShowWindow(self._hwnd, SW_SHOW)
        _user32.SetForegroundWindow(self._hwnd)
        if self.avatar_picker.hwnd:
            _user32.SetFocus(self.avatar_picker.hwnd)

    def close(self) -> None:
        if self._hwnd:
            _user32.DestroyWindow(self._hwnd)
        self._free_resources()

    def _free_resources(self) -> None:
        if self._resources_freed:
            return
        self._resources_freed = True
        for font in self._fonts.values():
            if font:
                _gdi32.DeleteObject(font)
        self._fonts.clear()

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _font(self, size: float, weight: int = FW_NORMAL) -> int:
        key = (round(size * 10), weight)
        cached = self._fonts.get(key)
        if cached:
            return cached
        height = -max(8, round(size * self._scale))
        font = _gdi32.CreateFontW(
            height, 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET,
            0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI",
        )
        self._fonts[key] = font
        return font

    def _collect_choices(self) -> None:
        # 延迟导入，避免和 main 循环引用（library 里也会延迟取 web_dir）
        from .avatar.library import CUSTOM, avatar_choices

        self._avatars = [
            (folder, f"★ {name}" if origin == CUSTOM else name)
            for folder, name, origin in avatar_choices()
        ]

    def _import_avatar(self) -> None:
        from .avatar.importing import import_pack
        from .ui import message_box, pick_folder

        chosen = pick_folder(self._hwnd or 0, "选形象包：文件夹，或压缩包（.zip）")
        if not chosen:
            return
        result = import_pack(chosen)
        if result.needs_overwrite:
            if not message_box(self._hwnd or 0, result.message, "导入形象包", confirm=True):
                return
            result = import_pack(chosen, overwrite=True)
        if not result.ok:
            message_box(self._hwnd or 0, result.message, "没导进来", warn=True)
            return
        text = result.message
        if result.details:
            text += "\n\n" + "\n".join(result.details)
        message_box(self._hwnd or 0, text, "导入完成")
        self._reload_avatars(result.pack_id)

    def _reload_avatars(self, pack_id: str) -> None:
        self._collect_choices()
        ids = [folder for folder, _name in self._avatars]
        index = ids.index(pack_id) if pack_id in ids else 0
        self.avatar_picker.reload(self._avatars, index)

    # ---------- 建控件 ----------

    def _at(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        """页内逻辑坐标 → 对话框客户区像素坐标（页从页签的内框算起）。"""
        return (self._ox + self._px(x), self._oy + self._px(y),
                self._px(w), self._px(h))

    def _native(self, cls: str, text: str, x: int, y: int, w: int, h: int,
                ident: int, style: int, focusable: bool = False,
                page: int | None = None) -> int:
        """建一个原生控件。坐标按页算，控件挂在对话框上（页签只当标题）。

        `page=-1` 表示"不跟页走"：页脚这类永远显示的控件，坐标是对话框的
        客户区，不加页内偏移。
        """
        if page is not None and page < 0:
            px, py, pw, ph = self._px(x), self._px(y), self._px(w), self._px(h)
        else:
            px, py, pw, ph = self._at(x, y, w, h)
        hwnd = _user32.CreateWindowExW(
            0, cls, text, style, px, py, pw, ph,
            self._hwnd, wt.HMENU(ident), _kernel32.GetModuleHandleW(None), None,
        )
        if not hwnd:
            raise OSError(f"控件创建失败：{cls}，错误码 {ctypes.get_last_error()}")
        _user32.SendMessageW(hwnd, WM_SETFONT, self._font(12), 1)
        index = self._building if page is None else page
        if index >= 0:
            self._pages[index].append(hwnd)
            if focusable:
                self._focusables[index].append(hwnd)
        return hwnd

    def _label(self, text: str, x: int, y: int, w: int, h: int,
               bold: bool = False, page: int | None = None,
               ellipsis: bool = False) -> int:
        style = WS_CHILD | WS_VISIBLE | (SS_ENDELLIPSIS if ellipsis else SS_LEFT)
        hwnd = self._native("STATIC", text, x, y, w, h, 0, style, page=page)
        if bold:
            _user32.SendMessageW(hwnd, WM_SETFONT, self._font(13, FW_SEMIBOLD), 1)
        return hwnd

    def _edit(self, x: int, y: int, w: int, h: int, ident: int, text: str = "",
              multiline: bool = False, cue: str = "", limit: int = 0) -> int:
        style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_BORDER
        if multiline:
            style |= ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN | WS_VSCROLL
        else:
            style |= ES_AUTOHSCROLL
        hwnd = self._native("EDIT", text, x, y, w, h, ident, style, focusable=True)
        margin = self._px(6)
        _user32.SendMessageW(
            hwnd, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN,
            margin | (margin << 16),
        )
        if limit:
            _user32.SendMessageW(hwnd, EM_SETLIMITTEXT, limit, 0)
        if cue and not multiline:
            # 系统只记指针、不复制内容：缓冲区得挂着活到窗口销毁，
            # 否则下一次分配内存时提示语会变成一串乱码（踩过）。
            buffer = ctypes.create_unicode_buffer(cue)
            self._cues.append(buffer)
            _user32.SendMessageW(
                hwnd, EM_SETCUEBANNER, 1,
                ctypes.cast(buffer, ctypes.c_void_p).value,
            )
        _route_keys(self, hwnd, multiline=multiline)
        return hwnd

    def _button(self, text: str, x: int, y: int, w: int, h: int, ident: int,
                default: bool = False, page: int | None = None) -> int:
        style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | (
            BS_DEFPUSHBUTTON if default else BS_PUSHBUTTON
        )
        hwnd = self._native("BUTTON", text, x, y, w, h, ident, style,
                            focusable=True, page=page)
        _route_keys(self, hwnd)
        return hwnd

    def _group(self, text: str, x: int, y: int, w: int, h: int) -> int:
        return self._native(
            "BUTTON", text, x, y, w, h, 0,
            WS_CHILD | WS_VISIBLE | BS_GROUPBOX,
        )

    def _build_controls(self) -> None:
        # 页签先建：页内容的位置要按它的内框算（TCM_ADJUSTRECT 是系统给的答案，
        # 比自己猜"标题栏多高、边框多宽"准得多）。
        tab = _user32.CreateWindowExW(
            0, "SysTabControl32", "",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_CLIPCHILDREN,
            self._px(TAB_X), self._px(TAB_Y), self._px(TAB_W), self._px(TAB_H),
            self._hwnd, wt.HMENU(ID_TABS), _kernel32.GetModuleHandleW(None), None,
        )
        if not tab:
            raise OSError(f"页签创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SendMessageW(tab, WM_SETFONT, self._font(12), 1)
        self.tabs = tab
        _route_keys(self, tab, enter_saves=False)
        for index, label in enumerate(("数字人", "回答与操作", "对话", "语音")):
            item = TCITEMW()
            item.mask = TCIF_TEXT
            buffer = ctypes.create_unicode_buffer(label)
            item.pszText = ctypes.cast(buffer, wt.LPWSTR)
            item.cchTextMax = len(label)
            _user32.SendMessageW(
                tab, TCM_INSERTITEMW, index,
                ctypes.cast(ctypes.byref(item), ctypes.c_void_p).value,
            )
        # fLarger=FALSE：给的是"页签整块"的矩形，要它算出里面能放内容的
        # 内框（传 TRUE 方向相反，会算出负的左上角，内容一路顶到标题栏上）。
        inner = wt.RECT(0, 0, self._px(TAB_W), self._px(TAB_H))
        _user32.SendMessageW(
            tab, TCM_ADJUSTRECT, 0, ctypes.addressof(inner)
        )
        self._ox = self._px(TAB_X) + inner.left
        self._oy = self._px(TAB_Y) + inner.top

        self._build_avatar_page()
        self._build_answer_page()
        self._build_brain_page()
        self._build_voice_page()

        # 页脚：保存提示 + 两个按钮（保存是默认按钮，回车就存）。
        # page=-1：它不跟页走，切页时不能跟着隐藏。
        storage_warning = data_location_notice()
        storage_text = (
            "软件文件夹写不进：设置和 Key 存在这台电脑，点这里看位置"
            if storage_warning
            else "配置在程序旁的 data 文件夹，跟着程序走。"
        )
        if storage_warning:
            self._storage_path = str(data_dir())
            self._storage_label = self._button(
                "设置和 Key 存在这台电脑，点这里看位置",
                20, FOOT_Y, 306, 28, ID_STORAGE, page=-1,
            )
        else:
            self._storage_label = self._label(
                storage_text, 24, FOOT_Y + 4, 300, 20,
                page=-1, ellipsis=True,
            )
        self.cancel_button = self._button(
            "取消", 336, FOOT_Y, 88, 30, ID_CANCEL, page=-1
        )
        self.save_button = self._button(
            "保存", 436, FOOT_Y, 108, 30, ID_SAVE, default=True, page=-1
        )
        self._footer = [self.cancel_button, self.save_button]

        self.set_page(0)

    def _begin(self, index: int) -> None:
        self._building = index

    def _build_avatar_page(self) -> None:
        self._begin(0)
        self._label("数字人", 6, 8, 200, 18, bold=True)
        self._label("一个人一套声音和人设；换人，这一整套跟着换。", 6, 28, 500, 18)

        avatar_ids = [folder for folder, _name in self._avatars]
        selected = (avatar_ids.index(self._current.avatar)
                    if self._current.avatar in avatar_ids else 0)
        self.avatar_picker = _AvatarPicker(
            self, 6, 58, 170, 126, ID_AVATAR, self._avatars, selected,
        )
        self.ctrl_avatar = self.avatar_picker.hwnd
        self._label("名字是形象自带的\n★＝你导入的\n点一行，右边就能看到",
                    388, 58, 142, 80)
        self._button("导入形象包…", 388, 146, 128, 26, ID_IMPORT_AVATAR)
        self._label("选文件夹或 zip", 388, 176, 128, 18)

        self._group("声音", 6, 198, 512, 190)
        self._label("音色", 18, 222, 60, 22)
        self.voice_picker = _VoiceCombo(
            self, 86, 218, 410, 26, ID_VOICE, self._current.tts_voice,
            voices_for(self._current.voice_platform),
        )
        self.ctrl_voice = self.voice_picker.hwnd
        self._label("语速", 18, 262, 60, 22)
        self.rate = _Slider(
            self, 86, 258, 300, 26, ID_RATE,
            _rate_to_slider(self._current.speech_rate),
        )
        self._rate_value = self._label("", 392, 258, 100, 22)
        self._label("音量", 18, 300, 60, 22)
        self.volume = _Slider(
            self, 86, 296, 300, 26, ID_VOLUME,
            max(0, min(100, self._current.tts_volume)),
        )
        self.volume.value = max(0, min(100, self._current.tts_volume))
        self.ctrl_volume = self.volume.hwnd
        self._volume_value = self._label("", 392, 296, 100, 22)
        # 归在这儿，跟音量一类：管的是"出声的那点事"，不是回答内容。
        # 原先只在右键里，2026-10-31 晚撤出右键后这里是唯一入口，所以保存了必须当场生效。
        self.sound_switch = _Checkbox(
            self, 18, 328, 460, 24, ID_SOUND, "状态音（打字、思考、答完的小音效）",
            self._current.sound,
        )
        self._voice_hint = self._label("", 18, 356, 470, 18)

        self._group("人设 · 它说话的样子", 6, 398, 512, 156)
        # 人设也是这个人自己的：和声音一起，换人整套跟着换。
        self.ctrl_persona = self._edit(
            18, 446, 470, 66, ID_PERSONA,
            text=self._current.persona,
            multiline=True,
            cue="例：调皮可爱，爱开玩笑，常叫学生「小朋友」",
            limit=PERSONA_LIMIT,
        )
        self._label("口吻、称呼、口头禅都行；留空＝不设。例：调皮可爱，常叫学生「小朋友」。",
                    18, 518, 480, 18)
        self._sync_rate_label()
        self._sync_volume_label()
        self._sync_voice_hint()

    def _build_answer_page(self) -> None:
        self._begin(1)
        self._label("回答 · 答多深、守多严", 6, 8, 300, 18, bold=True)

        self.deep_switch = _Checkbox(
            self, 6, 40, 320, 24, ID_DEEP, "深度回答",
            self._current.answer_style == "deep",
        )
        self._label("开＝想得更久、答得更长，开口要等几秒到十几秒；日常使用建议关。",
                    24, 68, 470, 18)

        self.strict_switch = _Checkbox(
            self, 6, 108, 320, 24, ID_STRICT, "严格模式",
            self._current.strict_grounding,
        )
        self._label("开＝只按课件和资料回答，不自由发挥；公开课、评比课更稳。",
                    24, 136, 470, 18)

        self.image_switch = _Checkbox(
            self, 6, 176, 320, 24, ID_IMAGE_SCAN, "识别课件图片",
            self._current.image_scan,
        )
        self._label("开＝备课把每页整页导给看图模型，图片页也答得上；多花几十秒。",
                    24, 204, 470, 18)

        self._group("操作 · 按住说话的键", 6, 240, 512, 176)
        self.hotkey_box = _HotkeyBox(
            self, 18, 288, 300, 28, ID_HOTKEY,
            parse_hotkey(self._current.hotkey),
        )
        self.ctrl_hotkey = self.hotkey_box.hwnd
        self._button("点此录制", 330, 288, 120, 28, ID_HOTKEY_ARM)
        self._hotkey_hint = self._default_hotkey_hint()
        self._hotkey_hint_kind = "info"
        self._hint_hwnd = self._label(self._hotkey_hint, 18, 326, 470, 62)

    def _build_brain_page(self) -> None:
        self._begin(2)
        self._label("对话 · 答题和看图", 6, 4, 400, 18, bold=True)
        self._label("平台、Key 和型号都在这页；型号一般不用动。", 6, 24, 496, 18)

        self._group("平台与 Key", 6, 44, 496, 130)
        self._label("平台", 18, 72, 60, 22, bold=True)
        brain_choices = self._bundle_platforms(LLM)
        self.platform_combo = _Combo(
            self, 90, 68, 290, 26, ID_PLATFORM,
            [item.name for item in brain_choices],
            self._platform_name(brain_choices, self._current.brain_platform),
        )
        self.ctrl_platform = self.platform_combo.hwnd
        self._label("换平台，整套换。", 388, 72, 110, 18)

        self._label("Key", 18, 106, 60, 22, bold=True)
        self.ctrl_key = self._edit(
            90, 102, 400, 26, ID_KEY,
            cue=self._key_cue(),
        )
        self._key_hint = self._label("", 90, 132, 400, 18)
        self.clear_switch = _Checkbox(
            self, 18, 154, 220, 24, ID_CLEAR_KEY, "清除 Key",
        )
        self._brain_status = self._label("", 250, 154, 240, 18, ellipsis=True)

        self._group("型号 · 一般不用动", 6, 186, 496, 200)
        self.model_combos: dict[str, _Combo] = {}
        self._model_desc: dict[str, int] = {}
        self._combo_kinds: dict[int, str] = {}
        for kind, ident, current, name, top in (
            (LLM, ID_LLM_MODEL, self._current.model, "答题", 214),
            (VISION, ID_VISION_MODEL, self._current.vision_model, "看图", 270),
            (EMBED, ID_EMBED_MODEL, self._current.embed_model, "按意思找", 326),
        ):
            self._label(name, 18, top, 64, 26, bold=True)
            platform_id = self._model_platform(kind)
            choices = [option.id for option in options(kind, platform_id)]
            keep = current if current in choices else default_model(kind, platform_id)
            combo = _Combo(
                self, 90, top - 4, 390, 26, ident,
                choices, keep, rows_limit=3,
            )
            self.model_combos[kind] = combo
            self._combo_kinds[ident] = kind
            self._model_desc[kind] = self._label(
                "", 90, top + 24, 390, 18, ellipsis=True
            )
            _user32.EnableWindow(combo.hwnd, bool(choices))
            self._sync_model_desc(kind)

        self.ctrl_llm_model = self.model_combos[LLM].hwnd
        self.ctrl_vision_model = self.model_combos[VISION].hwnd
        self.ctrl_embed_model = self.model_combos[EMBED].hwnd

        self._label("换平台会自动换它支持的型号；地址和协议不用填。\n"
                    "「按意思找」跟着平台自动填好，不用你动手。", 6, 392, 496, 36)
        self._refresh_brain()

    def _build_voice_page(self) -> None:
        self._begin(3)
        self._label("语音 · 识别和合成", 6, 4, 400, 18, bold=True)
        self._label("平台、Key 和型号都在这页；音色在「数字人」页选。", 6, 24, 496, 18)

        self._group("平台与 Key", 6, 44, 496, 130)
        self._label("平台", 18, 72, 60, 22, bold=True)
        voice_choices = self._bundle_platforms(TTS)
        self.voice_platform_combo = _Combo(
            self, 90, 68, 290, 26, ID_VOICE_PLATFORM,
            [item.name for item in voice_choices],
            self._platform_name(voice_choices, self._current.voice_platform),
        )
        self.ctrl_voice_platform = self.voice_platform_combo.hwnd
        self._label("音色跟着平台换。", 388, 72, 110, 18)

        self._label("Key", 18, 106, 60, 22, bold=True)
        self.ctrl_voice_key = self._edit(
            90, 102, 400, 26, ID_VOICE_KEY,
            cue=self._key_cue(),
        )
        self._voice_key_hint = self._label("", 90, 132, 400, 18)
        self.voice_clear_switch = _Checkbox(
            self, 18, 154, 220, 24, ID_VOICE_CLEAR, "清除 Key",
        )
        self._voice_status = self._label("", 250, 154, 240, 18, ellipsis=True)

        self._group("型号 · 一般不用动", 6, 186, 496, 170)
        for kind, ident, current, name, top in (
            (ASR, ID_ASR_MODEL, self._current.asr_model, "识别", 214),
            (TTS, ID_TTS_MODEL, self._current.tts_model, "合成", 270),
        ):
            self._label(name, 18, top, 64, 26, bold=True)
            platform_id = self._model_platform(kind)
            choices = [option.id for option in options(kind, platform_id)]
            keep = current if current in choices else default_model(kind, platform_id)
            combo = _Combo(
                self, 90, top - 4, 390, 26, ident,
                choices, keep, rows_limit=3,
            )
            self.model_combos[kind] = combo
            self._combo_kinds[ident] = kind
            self._model_desc[kind] = self._label(
                "", 90, top + 24, 390, 18, ellipsis=True
            )
            _user32.EnableWindow(combo.hwnd, bool(choices))
            self._sync_model_desc(kind)

        self.ctrl_asr_model = self.model_combos[ASR].hwnd
        self.ctrl_tts_model = self.model_combos[TTS].hwnd

        self._label("音色在「数字人」页选；换语音平台，清单当场跟着换。",
                    6, 372, 496, 18)
        self._label("和「对话」页选同一个平台时，Key 只用填一次，两页共用。",
                    6, 396, 496, 18)
        self._refresh_voice()

    # ---------- 接入页的取值与刷新 ----------

    def _bundle_platforms(self, kind: str):
        """这张卡能选哪几家：脑子要有对话能力，嘴耳朵要有识别或合成。"""
        wanted = (LLM,) if kind == LLM else (ASR, TTS)
        return [
            item for item in platforms()
            if any(supports(name, item.id) for name in wanted)
        ]

    @staticmethod
    def _platform_name(choices, platform_id: str) -> str:
        for item in choices:
            if item.id == platform_id:
                return item.name
        return choices[0].name if choices else ""

    def _brain_platform_id(self) -> str:
        choices = self._bundle_platforms(LLM)
        index = int(_user32.SendMessageW(self.ctrl_platform, CB_GETCURSEL, 0, 0))
        if 0 <= index < len(choices):
            return choices[index].id
        return self._current.brain_platform

    def _voice_platform_id(self) -> str:
        choices = self._bundle_platforms(TTS)
        index = int(_user32.SendMessageW(self.ctrl_voice_platform, CB_GETCURSEL, 0, 0))
        if 0 <= index < len(choices):
            return choices[index].id
        return self._current.voice_platform

    def _model_platform(self, kind: str) -> str:
        if kind == EMBED:
            # 坐标那一路不跟嘴和耳朵走：脑子那家有就用它，没有就用接了这服务的那家
            # （和装配层问的是同一个函数，界面不许自己另挑一家）。
            host = embed_platform(self._brain_platform_id())
            return host.id if host is not None else ""
        return self._brain_platform_id() if kind in (LLM, VISION) else self._voice_platform_id()

    def _on_brain_platform_changed(self) -> None:
        """换脑子那家：答题/看图/按意思找型号跟着换；Key 框清空，等老师重新贴。"""
        for kind in (LLM, VISION, EMBED):
            combo = self.model_combos[kind]
            current = combo.value
            platform_id = self._model_platform(kind)
            choices = [option.id for option in options(kind, platform_id)]
            keep = current if current in choices else default_model(kind, platform_id)
            combo.set_items(choices, keep)
            _user32.EnableWindow(combo.hwnd, bool(choices))
            self._sync_model_desc(kind)
        _user32.SetWindowTextW(self.ctrl_key, "")
        self.clear_switch.checked = False
        self._refresh_access()

    def _on_voice_platform_changed(self) -> None:
        """换嘴和耳朵那家：识别/合成型号、音色清单跟着换。"""
        platform_id = self._voice_platform_id()
        for kind in (ASR, TTS):
            combo = self.model_combos[kind]
            current = combo.value
            choices = [option.id for option in options(kind, platform_id)]
            keep = current if current in choices else default_model(kind, platform_id)
            combo.set_items(choices, keep)
            _user32.EnableWindow(combo.hwnd, bool(choices))
            self._sync_model_desc(kind)
        voices = voices_for(platform_id)
        self.voice_picker.set_voices(voices, self.voice_picker.selected_id)
        _user32.EnableWindow(self.voice_picker.hwnd, bool(voices))
        _user32.SetWindowTextW(self.ctrl_voice_key, "")
        self.voice_clear_switch.checked = False
        self._refresh_access()

    def _sync_model_desc(self, kind: str) -> None:
        combo = self.model_combos[kind]
        platform_id = self._model_platform(kind)
        if not options(kind, platform_id):
            self._set_static(self._model_desc[kind], "这个平台没有可选的型号")
            return
        choice = resolve_model(kind, combo.value, platform_id=platform_id)
        self._set_static(
            self._model_desc[kind], choice.describe()
        )

    def _key_on_hand(self, platform_id: str, hwnd: int, clear: _Checkbox) -> str:
        """这一格现在算不算有 Key：勾了清除＝没有；手打了＝有；否则看盘上。"""
        if clear.checked:
            return ""
        typed = _text_of(hwnd).strip()
        if typed:
            return typed
        saved = self._current.key_for(platform_id)
        if not saved and platform_id == self._current.brain_platform:
            saved = str(self._current.api_key or "")
        return saved

    @staticmethod
    def _key_cue(key: str = "") -> str:
        if key:
            return f"已配置 …{key[-4:]}"
        return "粘贴 Key"

    def _set_cue(self, hwnd: int, text: str) -> None:
        buffer = ctypes.create_unicode_buffer(text)
        self._cues.append(buffer)
        _user32.SendMessageW(hwnd, EM_SETCUEBANNER, 1,
                             ctypes.cast(buffer, ctypes.c_void_p).value)

    def _key_hint_text(self, kind: str, platform_id: str) -> str:
        if kind == LLM:
            wanted = ((LLM, "答题"), (VISION, "看图"), (EMBED, "按意思找"))
        else:
            wanted = ((ASR, "识别"), (TTS, "合成"))
        caps = [label for name, label in wanted if supports(name, platform_id)]
        missing = [label for name, label in wanted if not supports(name, platform_id)]
        text = "这个 Key 能用：" + "、".join(caps) if caps else "这个平台没有能用的功能"
        if missing:
            text += "；没有：" + "、".join(missing)
        if kind == TTS and supports(TTS, platform_id):
            text += "；音色在「数字人」页选"
        return text

    @staticmethod
    def _status_text(kind: str, platform_id: str, has_key: bool) -> str:
        key = "有 Key" if has_key else "没 Key"
        if kind == LLM:
            talk = "答题 ✓" if supports(LLM, platform_id) else "答题 ✗"
            see = "看图 ✓" if supports(VISION, platform_id) else "看图 ✗"
            return f"{talk}  {see} · {key}"
        asr = "识别 ✓" if supports(ASR, platform_id) else "识别 ✗"
        tts = "合成 ✓" if supports(TTS, platform_id) else "合成 ✗"
        count = len(voices_for(platform_id))
        voice = f"音色 {count}" if count else "音色无"
        return f"{asr}  {tts} · {voice} · {key}"

    def _refresh_brain(self) -> None:
        brain = self._brain_platform_id()
        same = bool(getattr(self, "ctrl_voice_key", 0)) and brain == self._voice_platform_id()
        locked = self.clear_switch.checked or (same and self.voice_clear_switch.checked)
        brain_key = self._key_on_hand(brain, self.ctrl_key, self.clear_switch)
        if locked:
            brain_key = ""
        # 同一家时两页共用一把 Key：语音页刚填的，也要让对话页的状态跟上。
        elif (same and not _text_of(self.ctrl_key).strip()
              and not self.voice_clear_switch.checked):
            typed = _text_of(self.ctrl_voice_key).strip()
            if typed:
                brain_key = typed
        self._set_cue(self.ctrl_key, self._key_cue(brain_key))
        _user32.EnableWindow(self.ctrl_key, not locked)
        self._set_static(
            self._key_hint,
            "勾上清除：保存后会删掉这个平台的 Key，框里填的也不保存。"
            if locked
            else self._key_hint_text(LLM, brain),
        )
        self._set_static(self._brain_status, self._status_text(LLM, brain, bool(brain_key)))

    def _refresh_voice(self) -> None:
        if not getattr(self, "ctrl_voice_key", 0):
            return
        voice = self._voice_platform_id()
        brain = self._brain_platform_id()
        same = brain == voice
        brain_key = self._key_on_hand(brain, self.ctrl_key, self.clear_switch)
        typed = _text_of(self.ctrl_voice_key).strip()
        if same:
            cleared = self.clear_switch.checked or self.voice_clear_switch.checked
            voice_key = "" if cleared else (typed or brain_key)
        else:
            voice_key = self._key_on_hand(voice, self.ctrl_voice_key, self.voice_clear_switch)
        locked = self.voice_clear_switch.checked or (same and self.clear_switch.checked)
        if locked:
            cue = "勾上清除，保存后删掉"
        elif same:
            cue = (
                f"同上（「对话」页已配置 …{brain_key[-4:]}）"
                if brain_key else "同上（和「对话」页共用 Key）"
            )
        else:
            cue = self._key_cue(voice_key)
        self._set_cue(self.ctrl_voice_key, cue)
        _user32.EnableWindow(self.ctrl_voice_key, not locked)
        _user32.EnableWindow(self.voice_clear_switch.hwnd, True)
        if locked:
            hint = "勾上清除：保存后会删掉这个平台的 Key，框里填的也不保存。"
        elif same:
            hint = "和「对话」页是同一个平台：Key 只用填一次，在哪页填都行。"
        else:
            hint = self._key_hint_text(TTS, voice)
        self._set_static(self._voice_key_hint, hint)
        self._set_static(self._voice_status, self._status_text(TTS, voice, bool(voice_key)))

    def _refresh_access(self) -> None:
        """统一刷新入口：哪一页的控件已经建好就刷哪一页。"""
        if getattr(self, "ctrl_key", 0):
            self._refresh_brain()
        if getattr(self, "ctrl_voice_key", 0):
            self._refresh_voice()

    # ---------- 页切换 ----------

    def set_page(self, index: int) -> None:
        index = max(0, min(index, len(self._pages) - 1))
        if self._page != index and self.hotkey_box.recording:
            self.hotkey_box.cancel()
        for page_index, page in enumerate(self._pages):
            for hwnd in page:
                _user32.ShowWindow(hwnd, SW_SHOW if page_index == index else SW_HIDE)
        self._page = index
        _user32.SendMessageW(self.tabs, TCM_SETCURSEL, index, 0)

    def _focus_list(self) -> list[int]:
        # 置灰的控件（勾了"清除 Key"后的 Key 框）还在焦点表里，但 SetFocus 对它
        # 不生效：不过滤掉的话 Tab 会算到它头上，焦点原地卡死。页签和页脚按钮
        # 不会置灰，直接放进去。
        page = [hwnd for hwnd in self._focusables[self._page]
                if _user32.IsWindowEnabled(hwnd) and _user32.IsWindowVisible(hwnd)]
        return [self.tabs, *page, *self._footer]

    def focus_next(self, current: int, backwards: bool = False) -> None:
        items = self._focus_list()
        # 个别原生控件的焦点会落在它的子窗口上，而焦点名单登记的是父窗口；
        # 不认父窗口的话 Tab 会一路跳回页签，后面的控件再也走不到。
        if current not in items:
            parent = int(_user32.GetParent(current) or 0)
            if parent in items:
                current = parent
        try:
            position = items.index(current)
        except ValueError:
            position = -1
        step = -1 if backwards else 1
        _user32.SetFocus(items[(position + step) % len(items)])

    def _invalidate(self) -> None:
        if self._hwnd:
            _user32.InvalidateRect(self._hwnd, None, False)

    # ---------- 数值刷新 ----------

    def _set_static(self, hwnd: int, text: str) -> None:
        if hwnd:
            _user32.SetWindowTextW(hwnd, text)

    def _sync_rate_label(self) -> None:
        self._set_static(self._rate_value, f"{_slider_to_rate(self.rate.value):.2f}×")

    def _sync_volume_label(self) -> None:
        self._set_static(self._volume_value, f"{self.volume.value}%")

    def _sync_voice_hint(self) -> None:
        tuned = self._tuned()
        typed = " ".join(_text_of(self.ctrl_persona).split())
        standard = (
            self.voice_picker.selected_id == tuned["voice"]
            and abs(_slider_to_rate(self.rate.value) - float(tuned["rate"])) < 0.005
            and typed == tuned["persona"]
        )
        self._set_static(
            self._voice_hint,
            "这是它自己的一套，换人时整套跟着换；下面可以微调。" if standard
            else "这套还没保存；换人时会回到它记住的那套。",
        )

    def _on_clear_toggled(self) -> None:
        """勾了"清除"就把 Key 框置灰、把提示换成清除口径：两个动作互斥，看得见。"""
        self._refresh_access()

    def _on_voice_clear_toggled(self) -> None:
        self._refresh_access()

    def _tuned(self) -> dict[str, Any]:
        """当前形象记住的那一套；只认开窗时的那份快照，不读盘。"""
        return profile_for(self.avatar_picker.selected_id, self._saved)

    def _on_avatar_changed(self) -> None:
        """换了数字人＝换成这个形象自己那一套声音和人设：音色、语速、人设文字。

        回答深度是老师的教学偏好，不在「这套」里：换形象不动它，
        否则老师在另一页开的开关会自己关掉，看着像设置回退了。
        """
        tuned = self._tuned()
        self.voice_picker.set_selected_id(str(tuned["voice"]))
        self.rate.value = _rate_to_slider(float(tuned["rate"]))
        _user32.SetWindowTextW(self.ctrl_persona, str(tuned["persona"]))
        self._sync_rate_label()
        self._sync_voice_hint()

    def _on_slider(self) -> None:
        self._sync_rate_label()
        self._sync_volume_label()

    # ---------- 按键录制回调 ----------

    def _default_hotkey_hint(self) -> str:
        return ("点一下上面的框，然后直接按键盘上想用的键；"
                "建议 F9、F10 或右 Ctrl。")

    def _set_hint(self, text: str, kind: str) -> None:
        self._hotkey_hint = text
        self._hotkey_hint_kind = kind
        self._set_static(self._hint_hwnd, text)

    def _on_hotkey_armed(self) -> None:
        self._set_hint("直接按键盘上想用的键；和放映冲突会提示", "info")

    def _on_hotkey_modifier(self, name: str) -> None:
        self._set_hint(f"按住 {name}，再按一个普通键，例如 F9", "info")

    def _on_hotkey_rejected(self, text: str) -> None:
        self._set_hint(text, "warn")

    def _on_hotkey_captured(self, vk: int, mods: frozenset[str],
                            warning: str) -> None:
        label = hotkey_label(format_hotkey(vk, mods))
        if warning:
            self._set_hint(warning, "warn")
        else:
            self._set_hint(f"已记录：{label} · 放映时不会冲突", "ok")

    def _on_hotkey_cancelled(self) -> None:
        self._set_hint(self._default_hotkey_hint(), "info")

    # ---------- 窗口消息 ----------

    def _ctl_color(self, hdc: int, hwnd: int) -> int:
        """静态文字：白底（和页签内容区同色）+ 系统字色；提示行按提示级别换颜色。"""
        background = _user32.GetSysColorBrush(COLOR_WINDOW)
        _gdi32.SetBkMode(hdc, TRANSPARENT)
        _gdi32.SetBkColor(hdc, _user32.GetSysColor(COLOR_WINDOW))
        if hwnd == self._hint_hwnd and self._hotkey_hint_kind != "info":
            # 只给"和放映冲突""已记录"这类提示上色，其余一律系统字色
            color = (60, 120, 60) if self._hotkey_hint_kind == "ok" else (180, 40, 32)
            _gdi32.SetTextColor(hdc, _rgb(color))
        else:
            _gdi32.SetTextColor(hdc, _user32.GetSysColor(COLOR_WINDOWTEXT))
        return background

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            rect = wt.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            _user32.FillRect(
                wparam, ctypes.byref(rect),
                _user32.GetSysColorBrush(COLOR_WINDOW),
            )
            return 1
        if msg == WM_CTLCOLORSTATIC:
            return self._ctl_color(int(wparam), int(lparam))
        if msg == WM_CTLCOLORBTN:
            return _user32.GetSysColorBrush(COLOR_WINDOW)
        if msg == WM_COMMAND:
            control = int(wparam) & 0xFFFF
            notice = (int(wparam) >> 16) & 0xFFFF
            if control == ID_SAVE:
                self._save()
                return 0
            if control == ID_CANCEL:
                self.close()
                return 0
            if control == ID_STORAGE:
                from .ui import message_box

                message_box(
                    self._hwnd or 0,
                    "软件所在的文件夹写不进，所以设置和 Key 存在：\n\n"
                    f"{getattr(self, '_storage_path', '')}\n\n"
                    "离开教室前，请把这个文件夹里的个人资料处理好。",
                    "实际存储位置",
                    warn=True,
                )
                return 0
            if control == ID_HOTKEY_ARM:
                self.hotkey_box.arm()
                return 0
            if control == ID_CLEAR_KEY and notice == BN_CLICKED:
                self._on_clear_toggled()
                return 0
            if control == ID_VOICE_CLEAR and notice == BN_CLICKED:
                self._on_voice_clear_toggled()
                return 0
            if control in (ID_KEY, ID_VOICE_KEY) and notice == EN_CHANGE:
                self._refresh_access()
                return 0
            if control == ID_AVATAR and notice == LBN_SELCHANGE:
                self.avatar_picker._on_notify()
                return 0
            if control == ID_IMPORT_AVATAR and notice == BN_CLICKED:
                self._import_avatar()
                return 0
            if control == ID_VOICE and notice in (CBN_SELCHANGE, CBN_CLOSEUP):
                self._sync_voice_hint()
                return 0
            if control == ID_PLATFORM and notice in (CBN_SELCHANGE, CBN_CLOSEUP):
                self._on_brain_platform_changed()
                return 0
            if control == ID_VOICE_PLATFORM and notice in (CBN_SELCHANGE, CBN_CLOSEUP):
                self._on_voice_platform_changed()
                return 0
            if control in self._combo_kinds:
                # 只选不填：选中或收起时刷新下面那行介绍。
                if notice in (CBN_SELCHANGE, CBN_CLOSEUP):
                    self._sync_model_desc(self._combo_kinds[control])
                return 0
            return 0
        if msg == WM_HSCROLL:
            if self.rate.hwnd == int(lparam) or self.volume.hwnd == int(lparam):
                self._on_slider()
            return 0
        if msg == WM_NOTIFY:
            header = ctypes.cast(
                ctypes.c_void_p(int(lparam)), ctypes.POINTER(NMHDR)
            ).contents
            if header.idFrom == ID_TABS and header.code == TCN_SELCHANGE:
                index = int(_user32.SendMessageW(self.tabs, TCM_GETCURSEL, 0, 0))
                self.set_page(index)
            return 0
        if msg == WM_CLOSE:
            self.close()
            return 0
        if msg == WM_DESTROY:
            # 只销毁自己，绝不能 PostQuitMessage——那是整个程序退出
            self._hwnd = None
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ---------- 保存 ----------

    def _save(self) -> None:
        from .ui import message_box

        brain_id = self._brain_platform_id()
        voice_id = self._voice_platform_id()
        same = brain_id == voice_id
        brain_typed = "" if self.clear_switch.checked else _text_of(self.ctrl_key).strip()
        voice_typed = (
            "" if self.voice_clear_switch.checked
            else _text_of(self.ctrl_voice_key).strip()
        )
        for key in (brain_typed, voice_typed):
            if key and (
                len(key) < 8 or len(key) > 500
                or any(ch.isspace() for ch in key)
            ):
                message_box(
                    self._hwnd or 0,
                    "Key 看起来不对：中间不能有空格，长度也别太离谱。",
                    "填错了",
                    warn=True,
                )
                return

        keys = _keys_on_disk()
        # 老存档只有顶层一把 Key：build_settings 已经把它归到当时那家，
        # 这里把它并进分槽账，保存一次就完成搬家，不会因为"没重填"把它弄丢。
        for platform_id, value in self._current.provider_keys.items():
            keys.setdefault(platform_id, value)
        if same:
            # 同一家两页共用一把 Key：在哪页填都行，别填两把不一样的。
            if self.clear_switch.checked or self.voice_clear_switch.checked:
                keys.pop(brain_id, None)
            elif brain_typed and voice_typed and brain_typed != voice_typed:
                message_box(
                    self._hwnd or 0,
                    "同一个平台只能用一个 Key：两页填的不一样，删掉一个再保存。",
                    "Key 不一致",
                    warn=True,
                )
                return
            elif voice_typed:
                keys[brain_id] = voice_typed
            elif brain_typed:
                keys[brain_id] = brain_typed
        else:
            if self.clear_switch.checked:
                keys.pop(brain_id, None)
            elif brain_typed:
                keys[brain_id] = brain_typed
            if self.voice_clear_switch.checked:
                keys.pop(voice_id, None)
            elif voice_typed:
                keys[voice_id] = voice_typed

        # 脑子没 Key 不再拦保存：设置窗可能是来改别的开关的，拦死会让人觉得
        # "什么都没改却存不了"。状态格里写着"未填 Key"，下次启动也会弹设置。
        # 语音缺 Key 只影响出声，确认后可以保存，课上降级为看字。
        if (not same and not keys.get(voice_id)
                and not self._current.key_for(voice_id)
                and not message_box(
                    self._hwnd or 0,
                    "语音平台还没填 Key：保存后只能看字、不能说话。仍要保存吗？",
                    "语音没 Key",
                    warn=True,
                    confirm=True,
                )):
            return
        # 能力缺门不拦死：明确告诉老师会怎么降级，再由他决定。
        if (not supports(VISION, brain_id) and self.image_switch.checked
                and not message_box(
                    self._hwnd or 0,
                    "对话平台不支持看图：图片页会按文字答。仍要保存吗？",
                    "不支持看图",
                    warn=True,
                    confirm=True,
                )):
            return
        if not supports(ASR, voice_id) or not supports(TTS, voice_id):
            missing = "不能识别" if not supports(ASR, voice_id) else ""
            if not supports(TTS, voice_id):
                missing = (missing + "、不能合成") if missing else "不能合成"
            if not message_box(
                self._hwnd or 0,
                f"语音平台{missing}：保存后对应功能会降级。仍要保存吗？",
                "语音能力不全",
                warn=True,
                confirm=True,
            ):
                return

        model = self.model_combos[LLM].value or default_model(LLM, brain_id)
        vision_model = self.model_combos[VISION].value or default_model(VISION, brain_id)
        asr_model = self.model_combos[ASR].value or default_model(ASR, voice_id)
        tts_model = self.model_combos[TTS].value or default_model(TTS, voice_id)
        embed_model = (
            self.model_combos[EMBED].value
            or default_model(EMBED, self._model_platform(EMBED))
        )

        spec = self.hotkey_box.spec
        hotkey = format_hotkey(spec[0], spec[1]) if spec else self._current.hotkey

        avatar = self.avatar_picker.selected_id
        values: dict[str, Any] = {
            "avatar": avatar,
            "hotkey": hotkey,
            # 音色、语速、人设记在这个形象名下；换谁就换谁自己那套，格子名由设置表翻译。
            "tts_voice": self.voice_picker.selected_id,
            "speech_rate": _slider_to_rate(self.rate.value),
            "persona": " ".join(_text_of(self.ctrl_persona).split())[:PERSONA_LIMIT],
            "tts_volume": self.volume.value,
            "answer_style": "deep" if self.deep_switch.checked else "fast",
            "strict_grounding": self.strict_switch.checked,
            "image_scan": self.image_switch.checked,
            "sound": self.sound_switch.checked,
            "brain_platform": brain_id,
            "voice_platform": voice_id,
            "model": model,
            "vision_model": vision_model,
            "asr_model": asr_model,
            "tts_model": tts_model,
            "embed_model": embed_model,
            "provider_keys": keys,
            # 运行时快捷方式：脑子那家那把；真账只在 provider_keys。
            "api_key": keys.get(brain_id) or None,
        }

        # 盘上的键由设置表翻译；形象那一套同源换一张表写。
        changes = to_disk(values)
        changes["provider_keys"] = keys
        # 老的两本账（顶层 Key、手填地址）不再养着：留着会让"到底哪份是真的"又变成影子。
        changes["api_key"] = ""
        changes["api_key_platform"] = ""
        changes["llm_base_url"] = ""
        changes["avatar_profiles"] = to_profiles(values, avatar)
        # 旧的两本账（voice_sets / persona_sets）已经并进上面，清空免得两头各说各的。
        changes["voice_sets"] = {}
        changes["persona_sets"] = {}
        try:
            write_settings(strict=True, **changes)
        except OSError as exc:
            message_box(self._hwnd or 0, f"没能写入配置：{exc}", "保存失败", warn=True)
            return

        # 立刻生效的那一套，跟刚调好的一样；桌宠按同一个表贴到运行中的配置上。
        self._on_save(values)
        self.close()


# ---------- 兼容旧测试的小工具 ----------


def _work_area(near: int) -> tuple[int, int, int, int]:
    """离 `near` 最近那块屏幕的可用区域；拿不到就退回整块主屏。"""
    monitor = 0
    if near:
        monitor = _user32.MonitorFromWindow(
            wt.HWND(near), MONITOR_DEFAULTTONEAREST
        )
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if monitor and _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        r = info.rcWork
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    sw, sh = screen_size()
    return 0, 0, sw, sh


def _expand_to_window_rect(rect: wt.RECT, style: int, dpi: int) -> None:
    """把客户区尺寸涨成含标题栏的窗口尺寸。

    有 `AdjustWindowRectExForDpi` 就用它（Win10 1607+），按窗口自己的 DPI 算，
    标题栏高度才对得上；没有就退回系统版，至少比不算准。
    """
    for_dpi = getattr(_user32, "AdjustWindowRectExForDpi", None)
    if for_dpi is not None:
        for_dpi.restype = wt.BOOL
        for_dpi.argtypes = [
            ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL, wt.DWORD, wt.UINT,
        ]
        for_dpi(ctypes.byref(rect), style, False, 0, dpi)
    else:
        _user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, 0)


def _current_index(values: list[str], wanted: object) -> int:
    text = str(wanted or "")
    return values.index(text) if text in values else 0
