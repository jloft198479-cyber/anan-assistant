"""打字提问的小窗：识别没听清时的备用入口。

桌宠自己是 `WS_EX_NOACTIVATE`，收不到键盘，所以这扇窗必须是真的能拿焦点的
原生窗口。它只活几秒：回车发送、Esc 关闭、点到别处自动收起，关的时候把焦点
还给打开前的那个窗口（通常是全屏放映的 PowerPoint），别让老师还得再点一下。

输入框保留原生 EDIT：中文输入法、光标、选中、剪贴板都在它身上，自己画一个
可编辑框等于重造最不该重造的轮子。
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes as wt

from .avatar.window import WNDPROC, work_area_at
from .settings_ui import _fill, _round, _run_paint, _text

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
ES_AUTOHSCROLL = 0x0080

WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008

WM_DESTROY = 0x0002
WM_ACTIVATE = 0x0006
WM_SETFOCUS = 0x0007
WM_KILLFOCUS = 0x0008
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_SETFONT = 0x0030
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
WM_CTLCOLOREDIT = 0x0133
WM_GETDLGCODE = 0x0087

EM_SETCUEBANNER = 0x1501
EM_SETMARGINS = 0x00D3
EC_LEFTMARGIN = 0x0001
EC_RIGHTMARGIN = 0x0002
DLGC_WANTALLKEYS = 0x0004

WA_INACTIVE = 0
SW_SHOW = 5
GWLP_WNDPROC = -4
IDC_ARROW = 32512
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
DT_LEFT = 0x0000
FW_NORMAL = 400
FW_SEMIBOLD = 600
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5
TRANSPARENT = 1

CLASS_NAME = "DigitalHumanAskBox"
W = 460
H = 136
PAD = 18
TITLE_Y, TITLE_H = 12, 24
HINT_Y, HINT_H = 38, 16
FIELD_Y, FIELD_H = 60, 40
FOOT_Y, FOOT_H = 108, 17

BG = (255, 253, 248)
BORDER = (214, 219, 228)
INK = (30, 36, 48)
MUTED = (104, 110, 122)
FIELD = (255, 255, 255)

DEFAULT_HINT = "按住说话没听清时，在这里问也一样。"


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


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
_user32.RegisterClassW.restype = wt.ATOM
_user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
_user32.LoadCursorW.restype = wt.HANDLE
_user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
_user32.GetWindowLongPtrW.restype = ctypes.c_void_p
_user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.AttachThreadInput.restype = wt.BOOL
_user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
_user32.BringWindowToTop.restype = wt.BOOL
_user32.BringWindowToTop.argtypes = [wt.HWND]
_kernel32.GetCurrentThreadId.restype = wt.DWORD
_kernel32.GetCurrentThreadId.argtypes = []
_user32.IsWindow.restype = wt.BOOL
_user32.IsWindow.argtypes = [wt.HWND]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.SetFocus.argtypes = [wt.HWND]
_user32.GetKeyState.restype = ctypes.c_short
_user32.GetKeyState.argtypes = [ctypes.c_int]
_user32.GetDpiForWindow.restype = wt.UINT
_user32.GetDpiForWindow.argtypes = [wt.HWND]
_user32.SetWindowPos.restype = wt.BOOL
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.UINT,
]
_gdi32.SetBkMode.restype = ctypes.c_int
_gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
_gdi32.CreateSolidBrush.restype = wt.HGDIOBJ
_gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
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
_gdi32.DeleteObject.restype = wt.BOOL
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


def _rgb(color: tuple[int, int, int]) -> int:
    return color[0] | (color[1] << 8) | (color[2] << 16)


def _default_proc(hwnd, msg, wparam, lparam):
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_DEFAULT_PROC = WNDPROC(_default_proc)
_class_done = False


def _ensure_class() -> None:
    global _class_done
    if _class_done:
        return
    wc = _WNDCLASSW()
    wc.lpfnWndProc = ctypes.cast(_DEFAULT_PROC, ctypes.c_void_p)
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
    wc.lpszClassName = CLASS_NAME
    if not _user32.RegisterClassW(ctypes.byref(wc)):
        error = ctypes.get_last_error()
        if error != 1410:                 # 1410 = 已经注册过
            raise OSError(f"打字窗注册失败，错误码 {error}")
    _class_done = True


def _place_box(
    x: int, y: int, width: int, height: int,
    box_w: int, box_h: int, area: tuple[int, int, int, int],
    *, gap: int, edge: int,
) -> tuple[int, int]:
    """打字框该放哪 `(左, 上)`：贴桌宠上方，上面放不下就翻到下面，再夹进那块屏。

    夹的范围是"桌宠所在的那块屏"（`area`），不是主屏：副屏挂在主屏左边时
    坐标为负，按主屏夹会被硬拽回主屏、或跨在两屏交界处切掉一半（D5）。
    """
    area_left, area_top, area_right, area_bottom = area
    left = x + (width - box_w) // 2
    top = y - box_h - gap
    if top < area_top + edge:
        top = y + height + gap
    left = max(area_left + edge, min(left, area_right - box_w - edge))
    top = max(area_top + edge, min(top, area_bottom - box_h - edge))
    return left, top


class AskBox:
    """一扇会自己关的打字窗：回车发送、Esc 关闭、失去焦点就收起。"""

    def __init__(
        self, owner: int, on_submit: Callable[[str], None],
        scale: float = 1.0, hint: str = "",
    ) -> None:
        self._owner = owner
        self._on_submit = on_submit
        self._scale = max(0.75, float(scale))
        self._hint = hint.strip() or DEFAULT_HINT
        self._hwnd: int | None = None
        self._edit = 0
        self._edit_old = 0
        self._previous = 0
        self._shown = False
        self._closing = False
        self._proc = WNDPROC(self._wndproc)
        self._edit_proc = WNDPROC(self._edit_wndproc)
        self._fonts: dict[tuple[int, int], int] = {}
        self._field_brush = 0

    # ---------- 对外 ----------

    @property
    def alive(self) -> bool:
        return self._hwnd is not None

    @property
    def edit(self) -> int:
        return self._edit

    def text(self) -> str:
        if not self._edit:
            return ""
        length = int(_user32.SendMessageW(self._edit, WM_GETTEXTLENGTH, 0, 0))
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.SendMessageW(
            self._edit, WM_GETTEXT, length + 1, ctypes.cast(buffer, ctypes.c_void_p).value
        )
        return buffer.value

    def set_text(self, value: str) -> None:
        if self._edit:
            _user32.SetWindowTextW(self._edit, value)

    def show_near(self, x: int, y: int, width: int, height: int) -> None:
        """贴着桌宠显示：上面放不下就放下面，左右不越出屏幕。"""
        if self._hwnd:
            self.focus()
            return
        _ensure_class()
        p = self._px
        box_w, box_h = p(W), p(H)
        left, top = _place_box(
            x, y, width, height, box_w, box_h,
            work_area_at(x + width // 2, y + height // 2),
            gap=p(10), edge=p(8),
        )

        self._previous = _user32.GetForegroundWindow()
        self._hwnd = _user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW, CLASS_NAME, "打字提问", WS_POPUP,
            left, top, box_w, box_h, self._owner, None,
            _kernel32.GetModuleHandleW(None), None,
        )
        if not self._hwnd:
            raise OSError(f"打字窗创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SetWindowLongPtrW(
            self._hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )
        try:
            self._build_edit()
        except Exception:
            hwnd, self._hwnd = self._hwnd, None
            self._previous = 0
            if hwnd:
                _user32.DestroyWindow(hwnd)
            self._free_resources()
            raise
        _user32.ShowWindow(self._hwnd, SW_SHOW)
        self._take_foreground()
        _user32.SetFocus(self._edit)
        self._shown = True

    def focus(self) -> None:
        if self._hwnd:
            self._take_foreground()
            if self._edit:
                _user32.SetFocus(self._edit)

    def close(self) -> None:
        self._close(restore=False)

    def dismiss(self) -> None:
        """外面要拿回键盘（比如老师按了麦）：收掉框，焦点还给打开前的窗口。"""
        self._close(restore=True)

    # ---------- 内部 ----------

    def _take_foreground(self) -> None:
        """把焦点拿到这扇窗上。

        Windows 平时不许后台程序抢焦点。识别失败自动弹窗时，我们这个进程
        可能还算后台，`SetForegroundWindow` 会静默失败、字打不进去。临时挂到
        当前前台线程的输入队列上再要一次是标准解法，拿完立刻解开。
        """
        if not self._hwnd or _user32.GetForegroundWindow() == self._hwnd:
            return
        target = wt.HWND(self._hwnd)
        foreground = _user32.GetForegroundWindow()
        current = _kernel32.GetCurrentThreadId()
        other = (
            _user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        )
        attached = False
        if other and other != current:
            attached = bool(_user32.AttachThreadInput(current, other, True))
        try:
            _user32.SetForegroundWindow(target)
            _user32.BringWindowToTop(target)
        finally:
            if attached:
                _user32.AttachThreadInput(current, other, False)

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _font(self, size: float, weight: int = FW_NORMAL) -> int:
        key = (round(size * 10), weight)
        cached = self._fonts.get(key)
        if cached:
            return cached
        font = _gdi32.CreateFontW(
            -max(8, self._px(size)), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET,
            0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI",
        )
        self._fonts[key] = font
        return font

    def _build_edit(self) -> None:
        p = self._px
        self._edit = _user32.CreateWindowExW(
            0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL,
            p(PAD + 1), p(FIELD_Y + 1),
            p(W - PAD * 2 - 2), p(FIELD_H - 2),
            self._hwnd, None, _kernel32.GetModuleHandleW(None), None,
        )
        if not self._edit:
            raise OSError(f"输入框创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SendMessageW(self._edit, WM_SETFONT, self._font(14), 1)
        cue = ctypes.create_unicode_buffer("这一页的重点是什么？")
        _user32.SendMessageW(
            self._edit, EM_SETCUEBANNER, 1,
            ctypes.cast(cue, ctypes.c_void_p).value,
        )
        margin = max(1, p(10))
        _user32.SendMessageW(
            self._edit, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN,
            margin | (margin << 16),
        )
        self._edit_old = _user32.GetWindowLongPtrW(self._edit, GWLP_WNDPROC)
        _user32.SetWindowLongPtrW(
            self._edit, GWLP_WNDPROC, ctypes.cast(self._edit_proc, ctypes.c_void_p)
        )

    def _submit(self) -> None:
        text = self.text().strip()
        if not text:
            return                    # 空着按回车当没按，窗口留着
        callback = self._on_submit
        self._close(restore=True)
        callback(text)

    def _close(self, *, restore: bool) -> None:
        if self._closing:
            return
        self._closing = True
        hwnd, self._hwnd = self._hwnd, None
        self._shown = False
        self._edit = 0
        if hwnd:
            _user32.DestroyWindow(hwnd)
        self._free_resources()
        if restore:
            previous = self._previous
            self._previous = 0
            if previous and previous != self._owner and _user32.IsWindow(previous):
                _user32.SetForegroundWindow(previous)
        self._closing = False

    def _free_resources(self) -> None:
        for font in self._fonts.values():
            if font:
                _gdi32.DeleteObject(font)
        self._fonts.clear()
        if self._field_brush:
            _gdi32.DeleteObject(self._field_brush)
            self._field_brush = 0

    # ---------- 消息 ----------

    def _edit_wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_KEYDOWN:
            key = int(wparam)
            if key == VK_RETURN:
                self._submit()
                return 0
            if key == VK_ESCAPE:
                self._close(restore=True)
                return 0
            if key == VK_TAB:
                return 0            # 只有这一个输入框，Tab 没地方可去
        if msg == WM_CHAR and int(wparam) in (VK_RETURN, VK_ESCAPE, VK_TAB):
            return 0                # 别让系统再“叮”一声
        if msg == WM_GETDLGCODE:
            return DLGC_WANTALLKEYS
        return _user32.CallWindowProcW(self._edit_old, hwnd, msg, wparam, lparam)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            _run_paint(hwnd, self._paint)
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_CTLCOLOREDIT:
            dc = wt.HDC(int(wparam))
            if not self._field_brush:
                self._field_brush = _gdi32.CreateSolidBrush(_rgb(FIELD))
            _gdi32.SetTextColor(dc, _rgb(INK))
            _gdi32.SetBkColor(dc, _rgb(FIELD))
            return self._field_brush
        if msg == WM_SETFOCUS and self._edit:
            _user32.SetFocus(self._edit)
            return 0
        if msg == WM_ACTIVATE:
            if self._shown and (int(wparam) & 0xFFFF) == WA_INACTIVE:
                self._close(restore=False)   # 点到别处：各走各的，别把焦点抢回来
            return 0
        if msg == WM_CLOSE:
            self._close(restore=True)
            return 0
        if msg == WM_DESTROY:
            self._hwnd = None
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _paint(self, dc, width: int, height: int) -> None:
        p = self._px
        # 窗口本身是矩形：先把整块刷成底色，圆角外面才不会露出内存位图的黑
        _fill(dc, 0, 0, width, height, BG)
        _round(dc, 0, 0, width, height, p(12), fill=BG, border=BORDER)
        _text(
            dc, "打字问一句", p(PAD), p(TITLE_Y), width - p(PAD * 2), p(TITLE_H),
            self._font(15, FW_SEMIBOLD), INK,
        )
        _text(
            dc, self._hint, p(PAD), p(HINT_Y), width - p(PAD * 2), p(HINT_H),
            self._font(11), MUTED,
        )
        _round(
            dc, p(PAD), p(FIELD_Y), width - p(PAD * 2), p(FIELD_H), p(9),
            fill=FIELD, border=BORDER,
        )
        _text(
            dc, "回车发送 · Esc 关闭", p(PAD), p(FOOT_Y),
            width - p(PAD * 2), p(FOOT_H), self._font(10.5), MUTED,
        )
