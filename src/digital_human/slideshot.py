"""把课件某一页整页导出成 PNG：直接问 PowerPoint / WPS 要，不猜图在哪。

老师课件里的图有无数种贴法：嵌进页面的、设成背景的、链到外面文件的、
SVG 矢量图、艺术字……从 PPTX 的 XML 里挨个抠，永远有漏（实测第 2 页那张
整页风景图，python-pptx 连 image 都读不出来）。

`Slide.Export` 是 Office 自己的接口：它按老师看到的样子把整页画出来，
一张图全都有。所以开了图片识别，就一律整页导出，不做任何挑拣。

只在备课阶段用，运行时（老师提问）不碰这里。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Self

_PROGIDS = ("PowerPoint.Application", "KWPP.Application")


class SlideShooter:
    """一次打开、逐页导出、用完关掉。

    优先用老师已经开着的 PowerPoint/WPS——不能为了备课再拉起第二个实例，
    两个 PowerPoint 抢同一份文件是灾难。确实没开，才临时起一个，导完退出。
    """

    def __init__(self, path: str | Path, width: int = 1600) -> None:
        self.path = Path(path).resolve()
        self.width = width
        self.height = round(width * 9 / 16)
        self._app = None
        self._deck = None
        self._launched = False
        self._opened = False
        self._com = False
        self.ok = False

    def __enter__(self) -> Self:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        self._com = True
        try:
            self._attach(win32com.client)
        except Exception:
            # 没装 Office、文件被占用都算“导不出来”：退回抽图，课照上
            self.ok = False
            self._close()
        return self

    def __exit__(self, *exc_info) -> None:
        self._close()

    def _attach(self, com) -> None:
        for name in _PROGIDS:
            try:
                self._app = com.GetActiveObject(name)
                break
            except Exception:
                continue
        if self._app is None:
            # 没在跑：临时起一个，用完 Quit。PowerPoint 是单实例应用，
            # 真起不来也只是退回抽图，不影响备课。
            self._app = com.DispatchEx(_PROGIDS[0])
            self._launched = True
        deck = self._find_open()
        if deck is None:
            deck = self._app.Presentations.Open(str(self.path), True, False, False)
            self._opened = True
        self._deck = deck
        self._measure()
        self.ok = True

    def _find_open(self):
        """同一份文件已经开着就直接用——老师正放的这份不能另开一份。"""
        try:
            count = int(self._app.Presentations.Count)
        except Exception:
            return None
        for index in range(1, count + 1):
            try:
                item = self._app.Presentations(index)
                if os.path.normcase(str(item.FullName)) == os.path.normcase(str(self.path)):
                    return item
            except Exception:
                continue
        return None

    def _measure(self) -> None:
        """按这份课件的实际比例算高度，4:3 和 16:9 都不变形。"""
        try:
            setup = self._deck.PageSetup
            slide_w = float(setup.SlideWidth)
            slide_h = float(setup.SlideHeight)
            if slide_w > 0 and slide_h > 0:
                self.height = round(self.width * slide_h / slide_w)
        except Exception:
            pass

    def export(self, index: int, out_png: Path) -> bool:
        """导出第 index 页（课件里的可见序号）。失败返回 False，不抛。"""
        if not self.ok:
            return False
        try:
            self._deck.Slides(index).Export(
                str(out_png), "PNG", self.width, self.height
            )
        except Exception:
            return False
        return out_png.exists() and out_png.stat().st_size > 0

    def _close(self) -> None:
        if self._opened and self._deck is not None:
            try:
                self._deck.Close()
            except Exception:
                pass
        if self._launched and self._app is not None:
            try:
                self._app.Quit()
            except Exception:
                pass
        self._deck = None
        self._app = None
        if self._com:
            self._com = False
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
