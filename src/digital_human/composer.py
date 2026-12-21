"""条下面那一格里的原生输入框（收起时不存在）。

打字必须是原生 EDIT——输入法、光标、选中、剪贴板全在它身上；而 EDIT 只能住在
普通窗口里（逐像素透明的分层窗口放不了子窗口）。所以条是一扇分层窗，
圆角才有抗锯齿；打字框是这扇小平窗：它本来就是一整块平底矩形，不需要圆角。

点开条之后输入条才出现（`SW_SHOWNOACTIVATE` + 主动要焦点），收起就藏起来。
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes as wt

from .avatar.window import WNDPROC

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_imm32 = ctypes.WinDLL("imm32")

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
ES_AUTOHSCROLL = 0x0080

WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_SETFOCUS = 0x0007
WM_KILLFOCUS = 0x0008
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_COMMAND = 0x0111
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
EN_CHANGE = 0x0300

SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
GWLP_WNDPROC = -4
IDC_IBEAM = 32513
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_TAB = 0x09
IACE_DEFAULT = 0x0010
FW_NORMAL = 400
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5

CLASS_NAME = "DigitalHumanInput"


def _rgb(color: tuple[int, int, int]) -> int:
    return color[0] | (color[1] << 8) | (color[2] << 16)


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
        ("rgbReserved", ctypes.c_byte * 32),
    ]


_kernel32.GetModuleHandleW.restype = wt.HINSTANCE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
_kernel32.GetCurrentThreadId.restype = wt.DWORD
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
_user32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.IsWindow.restype = wt.BOOL
_user32.IsWindow.argtypes = [wt.HWND]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.SetFocus.argtypes = [wt.HWND]
_user32.GetFocus.restype = wt.HWND
_user32.GetForegroundWindow.restype = wt.HWND
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.AttachThreadInput.restype = wt.BOOL
_user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
_user32.SetWindowPos.restype = wt.BOOL
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.UINT,
]
_user32.BeginPaint.restype = wt.HDC
_user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.FillRect.restype = ctypes.c_int
_user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
_gdi32.CreateFontW.restype = wt.HFONT
_gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.DWORD, wt.LPCWSTR,
]
_gdi32.CreateSolidBrush.restype = wt.HGDIOBJ
_gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
_gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
_gdi32.SetBkColor.argtypes = [wt.HDC, wt.COLORREF]
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi32.CreateRoundRectRgn.restype = wt.HRGN
_gdi32.CreateRoundRectRgn.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
_user32.SetWindowRgn.restype = ctypes.c_int
_user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
_user32.InvalidateRect.restype = wt.BOOL
_user32.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

_class_done = False
_default_proc = None


def _ensure_class() -> None:
    global _class_done, _default_proc
    if _class_done:
        return
    # 函数指针要一直活着：窗口类靠它派发消息
    _default_proc = WNDPROC(lambda h, m, w, p: _user32.DefWindowProcW(h, m, w, p))
    wc = _WNDCLASSW()
    wc.lpfnWndProc = ctypes.cast(_default_proc, ctypes.c_void_p)
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_IBEAM))
    wc.lpszClassName = CLASS_NAME
    if not _user32.RegisterClassW(ctypes.byref(wc)):
        error = ctypes.get_last_error()
        if error != 1410:                 # 已经注册过
            raise OSError(f"打字框注册失败，错误码 {error}")
    _class_done = True


class InputLine:
    """一扇小窗 + 一枚铺满它的 EDIT：回车发送、Esc 收起、Tab 不跑。

    单行 EDIT 把字钉在自己窗口的顶上（不是垂直居中），所以 EDIT 不铺满整格：
    给它一条只比字高一点点的带子、再在格子里上下居中。否则框一高，字就贴顶，
    上面窄下面宽，怎么调字号都不匀。
    """

    def __init__(
        self,
        *,
        width: int,
        height: int,
        cue: str,
        px: int,
        bg: tuple[int, int, int],
        fg: tuple[int, int, int],
        faint: tuple[int, int, int] | None = None,
        on_submit: Callable[[str], bool | None] | None = None,
        on_escape: Callable[[], None] | None = None,
        on_text: Callable[[str], None] | None = None,
        on_key: Callable[[int], bool] | None = None,
        on_focus: Callable[[], None] | None = None,
        on_blur: Callable[[], None] | None = None,
    ) -> None:
        self._on_submit = on_submit
        self._on_escape = on_escape
        self._on_text = on_text
        self._on_key = on_key
        self._on_focus = on_focus
        self._on_blur = on_blur
        self._w = max(60, int(width))
        self._h = max(20, int(height))
        self._visible = False
        self._bg = bg
        self._fg = fg
        self._faint = faint or fg       # 空着时占位字的颜色（淡一档）
        self._empty = True
        self._x = self._y = -9999
        self._font = 0
        self._brush = 0
        self._proc = WNDPROC(self._wndproc)
        self._edit_proc = WNDPROC(self._edit_wndproc)

        _ensure_class()
        self._hwnd = _user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            CLASS_NAME, "打字", WS_POPUP,
            self._x, self._y, self._w, self._h,
            None, None, _kernel32.GetModuleHandleW(None), None,
        )
        if not self._hwnd:
            raise OSError(f"打字框创建失败，错误码 {ctypes.get_last_error()}")
        _user32.SetWindowLongPtrW(
            self._hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )
        self._brush = _gdi32.CreateSolidBrush(_rgb(bg))
        try:
            self._build_edit(cue, px)
        except Exception:
            hwnd, self._hwnd = self._hwnd, 0
            _user32.DestroyWindow(hwnd)
            raise
        self._round_corners()

    @property
    def hwnd(self) -> int:
        """这扇小窗的句柄（前台归属就是看它）。"""
        return self._hwnd

    @property
    def edit(self) -> int:
        return self._edit

    @property
    def visible(self) -> bool:
        return self._visible

    def place(self, x: int, y: int) -> None:
        """只挪位置；坐标没变就什么都不做，省掉无谓的窗口消息。"""
        if (x, y) == (self._x, self._y):
            return
        self._x, self._y = x, y
        _user32.SetWindowPos(self._hwnd, None, x, y, 0, 0,
                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def show(self) -> None:
        _user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
        self._visible = True

    def hide(self) -> None:
        if not self._visible:
            return
        _user32.ShowWindow(self._hwnd, SW_HIDE)
        self._visible = False

    def focus(self) -> None:
        """要前台、要焦点、把输入法接回来——三件事一次做完。

        后台进程直接 SetForegroundWindow 会被静默拒绝：先挂到当前前台线程的
        输入队列上再要一次。点条那一下已经给了许可，这里只负责把它用掉。
        """
        if not self._visible:
            return
        current = _kernel32.GetCurrentThreadId()
        foreground = _user32.GetForegroundWindow()
        other = _user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        attached = bool(other and other != current
                        and _user32.AttachThreadInput(current, other, True))
        try:
            _user32.SetForegroundWindow(self._hwnd)
            _user32.SetFocus(self._edit)
            _imm32.ImmAssociateContextEx(self._edit, None, IACE_DEFAULT)
        finally:
            if attached:
                _user32.AttachThreadInput(current, other, False)

    def text(self) -> str:
        length = int(_user32.SendMessageW(self._edit, WM_GETTEXTLENGTH, 0, 0))
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.SendMessageW(self._edit, WM_GETTEXT, length + 1,
                             ctypes.cast(buffer, ctypes.c_void_p).value)
        return buffer.value

    def clear(self) -> None:
        _user32.SetWindowTextW(self._edit, "")
        self._empty = True
        self._invalidate()

    def set_text(self, text: str) -> None:
        """程序替老师填字（命令候选窗选中后回填 `/重来`）。"""
        _user32.SetWindowTextW(self._edit, text)
        self._empty = not text
        self._invalidate()

    def submit(self) -> None:
        """回车走这一处：读字、交出去；空的不发。

        交出去被拒（语音没起来、课件还在读）就不清空：老师打的字留在框里，
        等能问了再按一次回车就行。先清再交，字就白打了（审查问题 30）。
        """
        text = self.text().strip()
        if not text:
            return
        if self._on_submit:
            accepted = self._on_submit(text)
            if accepted is False:
                return
        self.clear()

    def close(self) -> None:
        hwnd, self._hwnd = self._hwnd, 0
        self._visible = False
        self._edit = 0
        if hwnd:
            _user32.DestroyWindow(hwnd)
        if self._font:
            _gdi32.DeleteObject(self._font)
        if self._brush:
            _gdi32.DeleteObject(self._brush)
        self._font = self._brush = 0

    # ---------- 内部 ----------

    def _build_edit(self, cue: str, px: int) -> None:
        # 一条只比字高一点的带子：单行 EDIT 把字贴在带子顶上，band 居中后
        # 字的上下留白才一样宽。px + 7 是这一档字号的行高（13 → 20）。
        band = min(self._h, max(18, px + 7))
        top = (self._h - band) // 2
        self._edit = _user32.CreateWindowExW(
            0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL,
            0, top, self._w, band, self._hwnd, None,
            _kernel32.GetModuleHandleW(None), None,
        )
        if not self._edit:
            raise OSError(f"输入框创建失败，错误码 {ctypes.get_last_error()}")
        self._font = _gdi32.CreateFontW(
            -px, 0, 0, 0, FW_NORMAL, 0, 0, 0,
            DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI",
        )
        _user32.SendMessageW(self._edit, WM_SETFONT, self._font, 1)
        text = ctypes.create_unicode_buffer(cue)
        _user32.SendMessageW(self._edit, EM_SETCUEBANNER, 1,
                             ctypes.cast(text, ctypes.c_void_p).value)
        _user32.SendMessageW(self._edit, EM_SETMARGINS,
                             EC_LEFTMARGIN | EC_RIGHTMARGIN, 20 | (16 << 16))
        self._edit_old = _user32.GetWindowLongPtrW(self._edit, GWLP_WNDPROC)
        _user32.SetWindowLongPtrW(
            self._edit, GWLP_WNDPROC, ctypes.cast(self._edit_proc, ctypes.c_void_p)
        )

    def _fill(self, dc: int) -> None:
        rect = wt.RECT()
        _user32.GetClientRect(self._hwnd, ctypes.byref(rect))
        _user32.FillRect(dc, ctypes.byref(rect), self._brush)

    def _round_corners(self) -> None:
        """两头裁成半圆：和胶囊条同一套轮廓语言，不再是"圆角矩形"。"""
        if not self._hwnd:
            return
        region = _gdi32.CreateRoundRectRgn(0, 0, self._w + 1, self._h + 1,
                                           self._h, self._h)
        _user32.SetWindowRgn(self._hwnd, region, True)

    def _invalidate(self) -> None:
        """让输入框重画一次：占位字的颜色是按"空不空"现取的。"""
        if self._edit:
            _user32.InvalidateRect(self._edit, None, True)

    def _set_filled(self) -> None:
        empty = not self.text().strip()
        if empty != self._empty:
            self._empty = empty
            self._invalidate()
        if self._on_text:
            self._on_text(self.text())

    # ---------- 消息 ----------

    def _edit_wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_SETFOCUS:
            # 每次拿到焦点都把输入法接回来：点过别的程序再点回来，
            # 中文输入法可能已经不挂在这枚 EDIT 上了。
            _imm32.ImmAssociateContextEx(hwnd, None, IACE_DEFAULT)
            if self._on_focus:
                self._on_focus()
            return _user32.CallWindowProcW(self._edit_old, hwnd, msg, wparam, lparam)
        if msg == WM_KILLFOCUS:
            # 焦点走了：光标那圈金边要退回去（条那边靠这个重画一帧）
            if self._on_blur:
                self._on_blur()
            return _user32.CallWindowProcW(self._edit_old, hwnd, msg, wparam, lparam)
        if msg == WM_KEYDOWN:
            key = int(wparam)
            # 命令候选窗先挑：↑↓ 换项、回车执行、Esc 只关列表
            if self._on_key and self._on_key(key):
                return 0
            if key == VK_RETURN:
                self.submit()
                return 0
            if key == VK_ESCAPE:
                if self._on_escape:
                    self._on_escape()
                return 0
            if key == VK_TAB:
                return 0
        if msg == WM_CHAR and int(wparam) in (VK_RETURN, VK_ESCAPE, VK_TAB):
            return 0                  # 别让系统再"叮"一声
        if msg == WM_GETDLGCODE:
            return DLGC_WANTALLKEYS
        # 光标不在这里拦：原生的 EDIT 过程会用窗口类登记的 I 形光标。
        # 以前这里写 `return 1`（等于告诉系统"我已经设好了"）却一行 SetCursor
        # 都没调 —— 结果是光标保持进门前那个箭头，系统又被拦住不再覆盖。
        if msg == WM_DESTROY:
            self._edit = 0
            return 0
        return _user32.CallWindowProcW(self._edit_old, hwnd, msg, wparam, lparam)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            self._fill(wt.HDC(int(wparam)))
            return 1
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            dc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
            if dc:
                self._fill(dc)
                _user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_CTLCOLOREDIT:
            dc = wt.HDC(int(wparam))
            # 空着的时候整格只有占位字：用淡一档的色，和真打的字分得开
            color = self._faint if self._empty else self._fg
            _gdi32.SetTextColor(dc, _rgb(color))
            _gdi32.SetBkColor(dc, _rgb(self._bg))
            return self._brush
        if msg == WM_COMMAND and int(wparam) >> 16 == EN_CHANGE:
            self._set_filled()
            return 0
        if msg == WM_SETFOCUS and self._edit:
            # 焦点落在窗口自己身上时，一律转给输入框
            _user32.SetFocus(self._edit)
            return 0
        if msg == WM_CLOSE:
            self.hide()
            return 0
        if msg == WM_DESTROY:
            self._hwnd = 0
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)
