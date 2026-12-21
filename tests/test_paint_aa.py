"""抗锯齿绘制的回归：形状不能发虚，也不能少一列。

这两条都是踩过的：① 1px 描边默认会摊在相邻两列各 50%，肉眼就是"发虚"；
② 矩形放大 4 倍再缩回来时，终点坐标要补半个像素，否则右边和下边少 3/4 覆盖，
一条本该实心的边变成半透明。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes as wt

import numpy as np
import pytest

from digital_human import aa, gdiplus

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_user32.GetDC.restype = wt.HDC
_user32.GetDC.argtypes = [wt.HWND]
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi32.CreateDIBSection.restype = wt.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
]
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.CreateSolidBrush.restype = wt.HGDIOBJ
_gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HGDIOBJ]
_gdi32.DeleteObject.restype = wt.BOOL
_gdi32.DeleteDC.argtypes = [wt.HDC]
_gdi32.DeleteDC.restype = wt.BOOL
_user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]


class _BMIH(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _BMI(ctypes.Structure):
    _fields_ = [("bmiHeader", _BMIH), ("bmiColors", wt.DWORD * 3)]


BG = (247, 245, 242)
INK = (60, 60, 60)


class Canvas:
    """一块 32 位 DIB，画完直接读像素。"""

    def __init__(self, width: int, height: int) -> None:
        self._w, self._h = width, height
        self._screen = _user32.GetDC(None)
        self.hdc = _gdi32.CreateCompatibleDC(self._screen)
        bmi = _BMI()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        self._bits = ctypes.c_void_p()
        self._bmp = _gdi32.CreateDIBSection(
            self._screen, ctypes.byref(bmi), 0, ctypes.byref(self._bits), None, 0
        )
        _gdi32.SelectObject(self.hdc, self._bmp)
        brush = _gdi32.CreateSolidBrush(BG[0] | BG[1] << 8 | BG[2] << 16)
        _user32.FillRect(self.hdc, ctypes.byref(wt.RECT(0, 0, width, height)), brush)
        _gdi32.DeleteObject(brush)

    def close(self) -> None:
        _gdi32.DeleteObject(self._bmp)
        _gdi32.DeleteDC(self.hdc)
        _user32.ReleaseDC(None, self._screen)

    def pixels(self) -> np.ndarray:
        buf = (ctypes.c_ubyte * (self._w * self._h * 4)).from_address(self._bits.value)
        raw = np.frombuffer(buf, np.uint8).reshape(self._h, self._w, 4)
        return raw[:, :, 2::-1].copy()          # BGRA → RGB

    def row(self, y: int) -> list[tuple[int, int, int]]:
        return [tuple(int(v) for v in px) for px in self.pixels()[y]]


@pytest.fixture
def canvas():
    c = Canvas(120, 60)
    yield c
    c.close()


def _gdiplus_or_skip() -> None:
    if not gdiplus.available():
        pytest.skip("这个系统没有 gdiplus")


def test_a_one_pixel_border_lands_on_exactly_one_column(canvas) -> None:
    """1px 边框必须是一列实色，摊成两列 50% 就是"发虚"的根。

    实测过：默认 PixelOffsetMode 下 x=20 的边落在 153/153 两列（描边色 60、底色 247），
    设成 Half 之后才是 60/247。
    """
    _gdiplus_or_skip()
    assert gdiplus.round_rect(canvas.hdc, 20, 10, 60, 40, 8,
                              fill=(255, 255, 255), border=INK, width=1)
    row = canvas.row(30)
    hit = [(x, px[0]) for x, px in enumerate(row) if px[0] < 200]
    # 左边框压 x=20，右边框压 x=79（矩形是 20..79），中间不能再有过渡像素
    assert hit == [(20, 60), (79, 60)], f"边框应该只压两列实色，实际 {hit}"


def test_fill_covers_exactly_the_requested_pixels(canvas) -> None:
    """填充不能溢出，也不能少一列——少一列说明 4 倍画布的终点换算错了。"""
    _gdiplus_or_skip()
    assert gdiplus.round_rect(canvas.hdc, 20, 10, 60, 40, 4, fill=(255, 255, 255))
    row = canvas.row(30)
    white = [x for x, px in enumerate(row) if px[0] > 250]
    assert (white[0], white[-1]) == (20, 79)


def test_circle_is_antialiased(canvas) -> None:
    """圆的边缘要有中间色过渡，不能只有"实色"和"底色"两种。"""
    _gdiplus_or_skip()
    assert gdiplus.circle(canvas.hdc, 60, 30, 20, fill=INK)
    values = {px[0] for px in canvas.row(30)}
    assert values - {BG[0], INK[0]}, "圆边上找不到任何过渡像素，说明没走抗锯齿"


def test_aa_canvas_softens_corners() -> None:
    """aa.Canvas 的圆角必须有半透明过渡；硬边说明 4 倍超采样没生效。"""
    canvas = aa.Canvas((80, 40))
    canvas.rounded_rectangle((0, 0, 79, 39), radius=12, fill=(255, 255, 255, 255))
    alpha = np.asarray(canvas.finish())[:, :, 3]
    assert alpha.min() == 0 and alpha.max() == 255
    assert 0 < int(((alpha > 8) & (alpha < 247)).sum())


def test_aa_canvas_reaches_the_last_pixel() -> None:
    """满铺的圆角矩形，四边不能留半透明的缝。

    PIL 的框是闭区间：0..w-1 才是整幅。放大 4 倍后终点不补半个像素的话，
    最后一列只有 25% 覆盖，看着就是一圈浅边。
    """
    canvas = aa.Canvas((80, 40))
    canvas.rounded_rectangle((0, 0, 79, 39), radius=1, fill=(255, 255, 255, 255))
    alpha = np.asarray(canvas.finish())[:, :, 3]
    mid_y, mid_x = 20, 40
    assert alpha[mid_y, 79] == 255
    assert alpha[39, mid_x] == 255


def test_aa_canvas_text_is_not_supersampled() -> None:
    """文字按原尺寸画：4 倍放大再缩必然发虚，这条线不能被顺手带走。"""
    from digital_human.avatar.scene import font

    canvas = aa.Canvas((120, 30))
    canvas.text((4, 4), "抗锯齿", font=font(14), fill=(0, 0, 0, 255))
    alpha = np.asarray(canvas.finish())[:, :, 3]
    assert alpha.max() == 255
    # 文字上沿应该从第 4~5 行开始，说明没被放大
    assert alpha[:3].max() == 0


def test_settings_round_falls_back_to_gdi_without_gdiplus(monkeypatch, canvas) -> None:
    """GDI+ 不可用时不能白屏：退回 GDI 硬边也要画出来。"""
    from digital_human import settings_ui

    monkeypatch.setattr(settings_ui.gdiplus, "round_rect", lambda *a, **k: False)
    settings_ui._round(canvas.hdc, 20, 10, 60, 40, 6, fill=(255, 255, 255))
    assert canvas.row(30)[50][0] > 250


def test_settings_circle_falls_back_to_gdi_without_gdiplus(monkeypatch, canvas) -> None:
    from digital_human import settings_ui

    monkeypatch.setattr(settings_ui.gdiplus, "circle", lambda *a, **k: False)
    settings_ui._circle(canvas.hdc, 60, 30, 15, fill=(255, 255, 255))
    assert canvas.row(30)[60][0] > 250
