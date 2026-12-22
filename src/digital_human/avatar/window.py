"""Win32 分层窗口：逐像素 alpha、原子推送、点击穿透。

为什么不用 tkinter 的色键窗口（`-transparentcolor`）：

1. **色键只认"恰好等于键色"的像素**，半透明边缘一律画不出来，只能二值化成硬边，
   边缘必然有台阶。
2. **改窗口尺寸会重新合成**，中间那一帧露出的是窗口背景刷——这就是"矩形黑框闪现"。
   而且 Tk 的 `geometry()` 只是排队，真正的重排发生在空闲期，和贴图谁先谁后不确定。
3. **PhotoImage 是 Tk 侧对象**，销毁瞬间 item 的 `-image` 指向空，画面会空一帧。

`UpdateLayeredWindow` 一并解决三条：整窗一次原子提交、逐像素 alpha、尺寸固定不 resize。

坐标约定：
- 窗口尺寸在创建时定死，之后只 `move`，不改大小。
- 命中测试走 `WM_NCHITTEST` + `ScreenToClient`（lparam 是**屏幕坐标**，不是客户端坐标，
  这里搞错会导致点击穿透区域完全错位）。
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes as wt

import numpy as np

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_NCHITTEST = 0x0084
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSEMOVE = 0x0200
WM_MOUSEWHEEL = 0x020A
WM_SETCURSOR = 0x0020
WM_CAPTURECHANGED = 0x0215
WM_APP_WAKE = 0x8000 + 1
WM_DROPFILES = 0x0233

HTTRANSPARENT = -1
HTCLIENT = 1

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
IDC_ARROW = 32512
IDC_HAND = 32649
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
GW_HWNDPREV = 3        # GetWindow：Z 序里紧挨在我上面的那个窗口
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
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


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

_kernel32.GetModuleHandleW.restype = wt.HINSTANCE
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.CreateWindowExW.restype = wt.HWND
_user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
_user32.UpdateLayeredWindow.restype = wt.BOOL
_user32.UpdateLayeredWindow.argtypes = [
    wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
    wt.HDC, ctypes.POINTER(wt.POINT), wt.DWORD, ctypes.POINTER(BLENDFUNCTION), wt.DWORD,
]
_user32.LoadCursorW.restype = wt.HANDLE
_user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
_user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
_user32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT,
]
_gdi32.CreateDIBSection.restype = wt.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.SetCapture.argtypes = [wt.HWND]
_user32.ReleaseCapture.argtypes = []
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.DeleteObject.restype = wt.BOOL
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]

GWLP_WNDPROC = -4
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
# 不声明 argtypes 时 ctypes 按 32 位 int 传参：64 位上 HDROP 是 8 字节句柄，
# 高位一旦被截断就是野指针，shell32 里直接访问违例（进程秒退，Python 层拦不住）。
_shell32.DragQueryFileW.restype = wt.UINT
_shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wt.UINT, wt.LPWSTR, wt.UINT]
_shell32.DragFinish.restype = None
_shell32.DragFinish.argtypes = [ctypes.c_void_p]

# 焦点交接用到的 user32：句柄一律显式声明 argtypes，64 位上不截断
_user32.GetDC.restype = wt.HDC
_user32.GetDC.argtypes = [wt.HWND]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.GetForegroundWindow.restype = wt.HWND
_user32.IsWindow.restype = wt.BOOL
_user32.IsWindow.argtypes = [wt.HWND]

_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]


def foreground_window() -> int:
    # 句柄是空的时候 ctypes 会给 None：统一成 0，省得上游拿它去比较
    return _user32.GetForegroundWindow() or 0


def give_back_focus(previous: int) -> None:
    """把前台还给打开抽屉之前那扇窗（通常是在放映的 PPT）。"""
    if previous and _user32.IsWindow(previous):
        _user32.SetForegroundWindow(previous)


def screen_size() -> tuple[int, int]:
    return (_user32.GetSystemMetrics(SM_CXSCREEN), _user32.GetSystemMetrics(SM_CYSCREEN))


def virtual_screen_rect() -> tuple[int, int, int, int]:
    """所有显示器合起来的那块区域 (x, y, 宽, 高)，用来判断旧位置还在不在。"""
    return (
        _user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


MONITOR_DEFAULTTONEAREST = 2


def work_area_at(x: int, y: int) -> tuple[int, int, int, int]:
    """离这个点最近那块屏幕的可用区域 `(左, 上, 右, 下)`，已去掉任务栏。

    副屏常挂在主屏左边（负坐标）或上下方。拿主屏尺寸去夹浮窗，副屏上的右键菜单、
    打字框会被硬拽回主屏，或者卡在两屏交界处只剩一条（D5）。所以浮窗一律按
    "自己所在的那块屏"夹。取不到就退回整个虚拟桌面，至少不会跑出所有屏幕。
    """
    _user32.MonitorFromPoint.restype = wt.HANDLE
    _user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    _user32.GetMonitorInfoW.restype = wt.BOOL
    _user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
    monitor = _user32.MonitorFromPoint(wt.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if monitor and _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        r = info.rcWork
        return r.left, r.top, r.right, r.bottom
    vx, vy, vw, vh = virtual_screen_rect()
    return vx, vy, vx + vw, vy + vh


def cursor_pos() -> tuple[int, int]:
    """光标屏幕坐标。拖动必须用它——客户区坐标在窗口移动时会跳。"""
    pt = wt.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


_user32.SetCursor.argtypes = [wt.HANDLE]
_user32.SetCursor.restype = wt.HANDLE

_cursors: dict[bool, int] = {}


def set_pointer(hand: bool) -> None:
    """鼠标形状：可点的东西出手型，其余回箭头。

    句柄缓存着，每次只做 `SetCursor`——鼠标一动系统就问一次，别每次都去查表。
    同一个形状重复设等于没变，所以调用方不需要自己判"上次是不是已经设过"；
    反过来，调用方一旦自己判，光标从别的窗口移回来就再也不会被重设了。
    """
    if hand not in _cursors:
        _cursors[hand] = _user32.LoadCursorW(
            None, ctypes.c_void_p(IDC_HAND if hand else IDC_ARROW)
        )
    _user32.SetCursor(_cursors[hand])


def dpi_aware() -> None:
    """声明 DPI 感知。不声明的话，系统把窗口按 96dpi 栅格化再拉伸，边缘发虚。"""
    try:
        # PER_MONITOR_AWARE_V2，Win10 1703+
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        _user32.SetProcessDPIAware()


def pump_messages() -> bool:
    """处理本线程所有待处理消息。返回 False 表示收到 WM_QUIT。"""
    msg = wt.MSG()
    while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        if msg.message == WM_QUIT:
            return False
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
    return True


_user32.GetDpiForWindow.restype = wt.UINT
_user32.GetDpiForWindow.argtypes = [wt.HWND]


def window_is_above(hwnd: int, other: int) -> bool:
    """`hwnd` 是不是压在 `other` 上面。

    两个窗口都带 WS_EX_TOPMOST 时，谁最后被 SetWindowPos 谁在上面——创建
    顺序只是开局，人物一拖、菜单一关都可能翻过去。所以这事得能查、能纠，
    不能靠"我先建的所以我一直在上面"。

    `GW_HWNDPREV` 取的是**在它上面**的窗口，所以要从 `other` 往上爬着找
    `hwnd`：爬到就说明 hwnd 压在上面（反过来找会把结论弄反，实测踩过）。
    """
    probe = _user32.GetWindow(wt.HWND(other), GW_HWNDPREV)
    for _ in range(64):                      # 窗口数有限，防死循环
        if not probe:
            return False
        if probe == hwnd:
            return True
        probe = _user32.GetWindow(probe, GW_HWNDPREV)
    return False


def window_scale(hwnd: int) -> float:
    """这个窗口所在屏的缩放系数（1.0 = 96dpi）。

    界面元素按逻辑像素算好再乘它。不缩放的话，在 150% 的笔记本上菜单会小得看不见。
    """
    try:
        dpi = _user32.GetDpiForWindow(hwnd)
    except (AttributeError, OSError):
        return 1.0
    return (dpi or 96) / 96.0


class LayeredWindow:
    """固定尺寸的分层窗口，内容由调用方提供 BGRA 缓冲。"""

    _class_created = False
    _class_name = "DigitalHumanPet"

    def __init__(
        self,
        width: int,
        height: int,
        x: int,
        y: int,
        title: str = "pet",
        *,
        quit_on_destroy: bool = True,
    ) -> None:
        self.width = width
        self.height = height
        self.x = x
        self.y = y
        self._closed = False
        # 一个进程里可能有几个分层窗（桌宠、菜单）。只有主窗销毁才该退出消息循环，
        # 否则关个菜单就把整个程序带走了。
        self._quit_on_destroy = quit_on_destroy

        # 回调，全部可选
        self.on_click: Callable[[int, int], None] | None = None
        self.on_release: Callable[[int, int], None] | None = None
        self.on_move: Callable[[int, int], None] | None = None
        self.on_wheel: Callable[[int], None] | None = None
        self.on_right_click: Callable[[], None] | None = None
        # 鼠标捕获被别人抢走（Alt+Tab、弹窗）：拖到一半松手消息就收不到了，
        # 得有机会把"正按着"的状态清掉，否则下次鼠标一动窗口就自己跟着跳。
        self.on_capture_lost: Callable[[], None] | None = None
        # 系统每问一次"这块要什么光标"，就把落点交出去；回调自己设光标后返回
        # （`WM_SETCURSOR` 回 TRUE，系统就不会再拿类的箭头覆盖回去）。
        self.on_cursor: Callable[[int, int], None] | None = None
        self.on_wake: Callable[[], None] | None = None
        # 拖文件进窗口（OLE 挂不上时的退路，见 dropbox.attach）
        self.on_drop_files: Callable[[list[str]], None] | None = None

        self._proc = WNDPROC(self._wndproc)
        hinst = _kernel32.GetModuleHandleW(None)

        if not LayeredWindow._class_created:
            wc = WNDCLASSW()
            wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
            wc.lpszClassName = LayeredWindow._class_name
            if not _user32.RegisterClassW(ctypes.byref(wc)):
                err = ctypes.get_last_error()
                if err != 1410:          # 1410 = 类已注册，可以忽略
                    raise OSError(f"RegisterClass 失败，错误码 {err}")
            LayeredWindow._class_created = True

        self.hwnd = _user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE,
            LayeredWindow._class_name, title, WS_POPUP,
            x, y, width, height, None, None, hinst, None,
        )
        if not self.hwnd:
            raise OSError(f"CreateWindowEx 失败，错误码 {ctypes.get_last_error()}")

        # 窗口类只注册一次，类的 WNDPROC 绑的是**第一个**实例。再建第二个窗口
        # （比如右键菜单）时，它的消息会全部灌进第一个实例的过程里——菜单一销毁，
        # 主窗口收到 WM_DESTROY，整个程序就退了。每个实例必须换回自己的过程。
        _user32.SetWindowLongPtrW(
            self.hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
        )

        self._hdc_screen = _user32.GetDC(None)
        self._hdc_mem = _gdi32.CreateCompatibleDC(self._hdc_screen)

        self._hbmp = None
        self._make_buffer(width, height)
        # WS_POPUP 默认没有 WS_VISIBLE，不显示的话 DWM 根本不合成这个窗口，
        # UpdateLayeredWindow 推上去的像素全白费。SW_SHOWNOACTIVATE 显示但不抢焦点。
        _user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        self.push(np.zeros((height, width, 4), np.uint8))

    def _make_buffer(self, width: int, height: int) -> None:
        if self._hbmp:
            _gdi32.DeleteObject(self._hbmp)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height        # 负数 = 顶朝下，和 numpy 行序一致
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        self._bits = ctypes.c_void_p()
        self._hbmp = _gdi32.CreateDIBSection(
            self._hdc_screen, ctypes.byref(bmi), DIB_RGB_COLORS,
            ctypes.byref(self._bits), None, 0,
        )
        if not self._hbmp:
            raise OSError(f"CreateDIBSection 失败，错误码 {ctypes.get_last_error()}")
        _gdi32.SelectObject(self._hdc_mem, self._hbmp)
        self._hit = np.zeros((height, width), np.uint8)

    def resize(self, width: int, height: int) -> None:
        """就地换尺寸，下一帧 `push` 时原子生效。

        不走"销毁重建"：重开一扇窗在屏上会闪一下。`UpdateLayeredWindow`
        的 `psize` 本身就带改尺寸，换好同尺寸的缓冲再推一帧即可。
        """
        if width == self.width and height == self.height:
            return
        self._make_buffer(width, height)
        self.width, self.height = width, height

    # ---------- 渲染 ----------

    def push(self, bgra: np.ndarray) -> None:
        """原子提交一帧。bgra 必须是预乘 alpha 的 (h, w, 4) uint8，顺序 B,G,R,A。"""
        buf = np.ascontiguousarray(bgra, dtype=np.uint8)
        if buf.shape != (self.height, self.width, 4):
            raise ValueError(f"缓冲形状 {buf.shape} 与窗口 {(self.height, self.width, 4)} 不符")
        ctypes.memmove(self._bits, buf.ctypes.data, buf.nbytes)
        size = wt.SIZE(self.width, self.height)
        src = wt.POINT(0, 0)
        dst = wt.POINT(self.x, self.y)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        if not _user32.UpdateLayeredWindow(
            self.hwnd, self._hdc_screen, ctypes.byref(dst), ctypes.byref(size),
            self._hdc_mem, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA,
        ):
            raise OSError(f"UpdateLayeredWindow 失败，错误码 {ctypes.get_last_error()}")

    def move(self, x: int, y: int) -> None:
        """只挪位置，不动尺寸，也不动层叠顺序。内容不变，不必重推。

        必须带 `SWP_NOZORDER`：不带的话每次调用都等于"置顶到最前"。条每帧都
        跟着角色挪一次，于是它每 60ms 把自己抬一次——打字框明明更晚创建，
        还是被条压在下面，点不到也看不见。
        坐标没变就什么都不做：每帧调用方白来的 Win32 调用省掉（N4）。
        """
        if (x, y) == (self.x, self.y):
            return
        self.x, self.y = x, y
        _user32.SetWindowPos(
            self.hwnd, None, x, y, 0, 0,
            SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOZORDER,
        )

    def raise_topmost(self) -> None:
        """防止被别的置顶窗口压住。"""
        _user32.SetWindowPos(
            self.hwnd, wt.HWND(HWND_TOPMOST), 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def place_above(self, other: int) -> None:
        """插到 `other` 正上方——只越过它，不越过别人。

        同是置顶窗时，`raise_topmost()` 会跑到整条置顶队列的最前面，把后开的
        设置窗也一起盖住；"要压在谁前面"只该越过那一个。

        Win32 的 z 序是"上→下"：`SetWindowPos(hwnd, X)` 是把 hwnd 插到 X
        **下面**。所以先拿到 `other` 上面那扇，再插到它下面，才是压在
        `other` 正上方；`other` 已是最顶那扇时直接置顶。
        """
        above = _user32.GetWindow(wt.HWND(other), GW_HWNDPREV)
        if not above:
            self.raise_topmost()
            return
        _user32.SetWindowPos(
            self.hwnd, wt.HWND(above), 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def screen_size(self) -> tuple[int, int]:
        return (
            _user32.GetSystemMetrics(SM_CXSCREEN),
            _user32.GetSystemMetrics(SM_CYSCREEN),
        )

    # ---------- 消息 ----------

    def pump(self) -> bool:
        """处理所有待处理消息。返回 False 表示窗口已关闭。"""
        if not pump_messages():
            self._closed = True
        return not self._closed

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        _user32.DestroyWindow(self.hwnd)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_NCHITTEST:
            # lparam 是屏幕坐标，必须转成客户区坐标再查 alpha，
            # 否则窗口一挪位置，可点区域就整体错位。
            pt = wt.POINT(
                ctypes.c_short(lparam & 0xFFFF).value,
                ctypes.c_short((lparam >> 16) & 0xFFFF).value,
            )
            _user32.ScreenToClient(hwnd, ctypes.byref(pt))
            if self._alpha_at(pt.x, pt.y) < 8:
                return HTTRANSPARENT
            return HTCLIENT

        if msg == WM_SETCURSOR:
            # lparam 低字是命中码，wparam 是"光标归谁"。两个都对上才轮到我们说话；
            # 顺序上它比 WM_MOUSEMOVE 早，所以在这里定光标才是"当帧生效"。
            if (self.on_cursor is not None
                    and int(wparam) == int(self.hwnd)
                    and (int(lparam) & 0xFFFF) == HTCLIENT):
                pt = wt.POINT()
                _user32.GetCursorPos(ctypes.byref(pt))
                _user32.ScreenToClient(hwnd, ctypes.byref(pt))
                self.on_cursor(pt.x, pt.y)
                return 1
            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        if msg == WM_LBUTTONDOWN:
            _user32.SetCapture(hwnd)          # 不捕获的话，鼠标拖出窗口就断了
            if self.on_click:
                self.on_click(
                    ctypes.c_short(lparam & 0xFFFF).value,
                    ctypes.c_short((lparam >> 16) & 0xFFFF).value,
                )
            return 0

        if msg == WM_LBUTTONUP:
            # 先派回松手回调，再释放捕获：ReleaseCapture 会同步发 WM_CAPTURECHANGED，
            # 如果先释放，"按下"状态在回调前就被清掉，点击就永远不成立。
            if self.on_release:
                self.on_release(
                    ctypes.c_short(lparam & 0xFFFF).value,
                    ctypes.c_short((lparam >> 16) & 0xFFFF).value,
                )
            _user32.ReleaseCapture()
            return 0

        if msg == WM_MOUSEMOVE:
            if self.on_move:
                self.on_move(
                    ctypes.c_short(lparam & 0xFFFF).value,
                    ctypes.c_short((lparam >> 16) & 0xFFFF).value,
                )
            return 0

        if msg == WM_CAPTURECHANGED:
            if self.on_capture_lost:
                self.on_capture_lost()
            return 0

        if msg == WM_MOUSEWHEEL:
            delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
            if self.on_wheel:
                self.on_wheel(delta)
            return 0

        if msg == WM_RBUTTONUP:
            if self.on_right_click:
                self.on_right_click()
            return 0

        if msg == WM_DROPFILES:
            # 只有在 OLE 拖放挂不上时才走这儿：松手才知道有文件，没有悬停高亮
            drop = ctypes.c_void_p(wparam)
            try:
                count = _shell32.DragQueryFileW(drop, 0xFFFFFFFF, None, 0)
                paths: list[str] = []
                for index in range(count):
                    length = _shell32.DragQueryFileW(drop, index, None, 0)
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    _shell32.DragQueryFileW(drop, index, buffer, length + 1)
                    paths.append(buffer.value)
                if self.on_drop_files and paths:
                    self.on_drop_files(paths)
            except Exception as exc:  # noqa: BLE001 - 窗口过程里抛出去，这条消息就永远没结果
                from ..config import log

                log(f"拖进来的路径没读出来：{type(exc).__name__}: {exc}")
            finally:
                # HDROP 是系统给的所有权句柄：收了就必须还，哪怕上面读路径失败
                _shell32.DragFinish(drop)
            return 0

        if msg == WM_APP_WAKE:
            if self.on_wake:
                self.on_wake()
            return 0

        if msg == WM_CLOSE:
            self.destroy()
            return 0

        if msg == WM_DESTROY:
            if self._quit_on_destroy:
                _user32.PostQuitMessage(0)
            return 0

        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _alpha_at(self, x: int, y: int) -> int:
        if 0 <= x < self.width and 0 <= y < self.height:
            return int(self._hit[y, x])
        return 0

    def set_hit_map(self, alpha: np.ndarray) -> None:
        """传入当前帧的 alpha 平面（h, w），用于命中测试和点击穿透判定。"""
        self._hit = alpha
