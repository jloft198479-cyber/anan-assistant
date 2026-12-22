"""GDI+ 抗锯齿绘制：Windows 自带的 GDI 画圆角、画圆不做抗锯齿，边缘全是台阶。

设置窗的卡片、开关、圆点、色标都从这里画。**接口故意和 GDI 那套同名同参**
（x/y 是左上角，单位像素），调用点只需要换个函数名，坐标不用重算。

为什么不用 PIL 画：设置窗是原生窗口，控件是子窗口，各有各的 HDC；
把每块都渲染成图再贴上去会把绘制拆成两套，还得处理父子窗口的裁剪。
GDI+ 就在同一个 HDC 上多走一步抗锯齿，改动面最小。

线程模型：所有调用都在 UI 线程的 WM_PAINT 里，启动一次全局有效。
gdiplus.dll 是系统自带（XP 起），不需要额外打包。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from typing import Self

_LIB = "gdiplus"

# GDI+ 的枚举（只列用到的）
_SMOOTHING_ANTIALIAS = 4
_UNIT_PIXEL = 2   # GpUnit: UnitPixel=2（1 是 UnitDisplay，传它会被判非法参数）
_FILL_ALTERNATE = 0
# 不设 PixelOffsetMode：GDI+ 默认就把整数坐标当像素边界，1px 描边正好压在一列上。
# 早期试过 Half（坐标对到像素中心），反而让 1px 边摊成两列各 50%（实测灰度
# 153/153），肉眼就是"发虚"。

_real = ctypes.c_float


class _StartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int),
        ("SuppressExternalCodecs", ctypes.c_int),
    ]


_lib = None
_token = ctypes.c_void_p()
_state = 0  # 0=没试过 1=可用 2=不可用（退到 GDI 硬边，不崩）


def available() -> bool:
    """GDI+ 能不能用。只尝试一次；失败就全程退回 GDI，界面难看但不出错。"""
    global _lib, _state
    if _state:
        return _state == 1
    try:
        _lib = ctypes.WinDLL(_LIB)
        _bind(_lib)
        startup = _StartupInput(1, None, 0, 0)
        if _lib.GdiplusStartup(ctypes.byref(_token), ctypes.byref(startup), None) == 0:
            _state = 1
        else:
            _state = 2
    except (OSError, AttributeError):
        _state = 2
    return _state == 1


def _bind(lib) -> None:
    P = ctypes.c_void_p
    lib.GdiplusStartup.argtypes = [P, P, P]
    lib.GdiplusStartup.restype = ctypes.c_int
    lib.GdipCreateFromHDC.argtypes = [wt.HDC, P]
    lib.GdipCreateFromHDC.restype = ctypes.c_int
    lib.GdipDeleteGraphics.argtypes = [P]
    lib.GdipSetSmoothingMode.argtypes = [P, ctypes.c_int]
    lib.GdipSetPixelOffsetMode.argtypes = [P, ctypes.c_int]
    lib.GdipCreateSolidFill.argtypes = [ctypes.c_uint32, P]
    lib.GdipDeleteBrush.argtypes = [P]
    lib.GdipCreatePen1.argtypes = [ctypes.c_uint32, _real, ctypes.c_int, P]
    lib.GdipDeletePen.argtypes = [P]
    lib.GdipCreatePath.argtypes = [ctypes.c_int, P]
    lib.GdipDeletePath.argtypes = [P]
    lib.GdipAddPathArc.argtypes = [P, _real, _real, _real, _real, _real, _real]
    lib.GdipAddPathEllipse.argtypes = [P, _real, _real, _real, _real]
    lib.GdipClosePathFigure.argtypes = [P]
    lib.GdipFillPath.argtypes = [P, P, P]
    lib.GdipDrawPath.argtypes = [P, P, P]


def _argb(color: tuple[int, int, int], alpha: int = 255) -> int:
    return (alpha << 24) | (color[0] << 16) | (color[1] << 8) | color[2]


class _Canvas:
    """一次绘制期间的 GDI+ 上下文。用 with 包起来，别让句柄漏出去。"""

    __slots__ = ("g",)

    def __init__(self, dc) -> None:
        self.g = ctypes.c_void_p()
        _lib.GdipCreateFromHDC(wt.HDC(dc), ctypes.byref(self.g))
        _lib.GdipSetSmoothingMode(self.g, _SMOOTHING_ANTIALIAS)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        if self.g:
            _lib.GdipDeleteGraphics(self.g)
            self.g = None

    # ---------- 形状 ----------

    def _path(self) -> ctypes.c_void_p:
        path = ctypes.c_void_p()
        _lib.GdipCreatePath(_FILL_ALTERNATE, ctypes.byref(path))
        return path

    def _fill(self, path, color) -> None:
        brush = ctypes.c_void_p()
        if _lib.GdipCreateSolidFill(_argb(color), ctypes.byref(brush)) == 0:
            _lib.GdipFillPath(self.g, brush, path)
            _lib.GdipDeleteBrush(brush)

    def _stroke(self, path, color, width: float) -> None:
        pen = ctypes.c_void_p()
        if _lib.GdipCreatePen1(_argb(color), _real(width), _UNIT_PIXEL,
                               ctypes.byref(pen)) == 0:
            _lib.GdipDrawPath(self.g, pen, path)
            _lib.GdipDeletePen(pen)

    def round_rect(self, x: float, y: float, w: float, h: float, radius: float,
                   fill=None, border=None, width: float = 1) -> None:
        # GDI 的 RoundRect(x, y, x+w, y+h) 右/下是开区间（只画到 x+w-1）；
        # GDI+ 的坐标是像素中心，直接给 w 会多画一列。这里统一成「覆盖到 x+w-1」，
        # 调用点和原来的 GDI 版完全一致，换了实现不会让界面整体胀一像素。
        right, bottom = w - 1, h - 1
        if fill is not None:
            path = self._path()
            _round_path(path, x, y, right, bottom, radius)
            self._fill(path, fill)
            _lib.GdipDeletePath(path)
        if border is not None and width > 0:
            # 实测：1px 笔落在整数坐标上正好压住一列；2px 以上不移半格就会摊成
            # 两列各 50%（灰度 153/153），所以粗边框整体挪半像素。
            inset = 0.0 if width <= 1 else 0.5
            path = self._path()
            _round_path(path, x + inset, y + inset, right - 2 * inset,
                        bottom - 2 * inset, max(0.0, radius - inset))
            self._stroke(path, border, width)
            _lib.GdipDeletePath(path)

    def circle(self, cx: float, cy: float, radius: float,
               fill=None, border=None, width: float = 1) -> None:
        # 圆保持对称：包围盒永远是 2r 宽（比 GDI 的 Ellipse 多占一列，但圆心不偏）
        if fill is not None:
            path = self._path()
            _lib.GdipAddPathEllipse(path, cx - radius, cy - radius,
                                    radius * 2, radius * 2)
            self._fill(path, fill)
            _lib.GdipDeletePath(path)
        if border is not None and width > 0:
            path = self._path()
            r = max(0.0, radius - (0.0 if width <= 1 else 0.5))
            _lib.GdipAddPathEllipse(path, cx - r, cy - r, r * 2, r * 2)
            self._stroke(path, border, width)
            _lib.GdipDeletePath(path)


def _round_path(path, x: float, y: float, w: float, h: float, radius: float) -> None:
    r = min(radius, w / 2, h / 2)
    if r <= 0:
        r = 0.0
    d = r * 2
    # 顺时针四段弧，起点在左上角竖边
    _lib.GdipAddPathArc(path, x, y, d, d, 180, 90)
    _lib.GdipAddPathArc(path, x + w - d, y, d, d, 270, 90)
    _lib.GdipAddPathArc(path, x + w - d, y + h - d, d, d, 0, 90)
    _lib.GdipAddPathArc(path, x, y + h - d, d, d, 90, 90)
    _lib.GdipClosePathFigure(path)


def round_rect(dc, x, y, w, h, radius, fill=None, border=None, width: float = 1) -> bool:
    """抗锯齿圆角矩形。返回 False 表示 GDI+ 不可用，调用方该退回 GDI。"""
    if not available():
        return False
    with _Canvas(dc) as canvas:
        canvas.round_rect(x, y, w, h, radius, fill, border, width)
    return True


def circle(dc, cx, cy, radius, fill=None, border=None, width: float = 1) -> bool:
    if not available():
        return False
    with _Canvas(dc) as canvas:
        canvas.circle(cx, cy, radius, fill, border, width)
    return True
