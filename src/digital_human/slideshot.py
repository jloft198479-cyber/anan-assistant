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
    """借用老师已经打开的同一份课件逐页导出；绝不启动或关闭办公软件。

    只连接现有实例，并且只使用已经打开的目标演示。找不到就标记不可用，
    由调用方退回抽取嵌入图片。早先“找不到就另起实例、用完退出”的做法，
    在单实例/连接异常时可能误关老师正在放映的演示软件（遗留 32）。
    """

    def __init__(self, path: str | Path, width: int = 1600) -> None:
        self.path = Path(path).resolve()
        self.width = width
        self.height = round(width * 9 / 16)
        self._app = None
        self._deck = None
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
            # 没在跑：不替老师启动 PowerPoint/WPS，安静退回抽嵌入图。
            return
        deck = self._find_open()
        if deck is None:
            # 正在运行但没打开这一份：也不代开，避免干扰老师当前窗口。
            return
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
        # 只释放自己手里的 COM 引用：不 Close 演示，更不 Quit 办公软件。
        self._deck = None
        self._app = None
        if self._com:
            self._com = False
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
