"""show.py 的 COM 选择逻辑：全靠假对象，不碰真的 PowerPoint/WPS。

要守住的三件事：
1. 只装一家的机器，老路（"PowerPoint.Application" 这个名字）照常能问；
2. 两家同时开着时，谁真的在放幻灯片就听谁的——课件文件也得跟着对；
3. 切页动画瞬间返回的 0 不能当页码用，拿 0 答题就是安静地答错页。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from digital_human import show


class ComFail(RuntimeError):
    """假对象里代替 COM 错误的异常。"""


class _FakeSlideView:
    def __init__(self, page: int) -> None:
        self.CurrentShowPosition = page


class _FakeSlideWindow:
    def __init__(self, page: int) -> None:
        self.View = _FakeSlideView(page)


class _FakeShowWindows:
    """SlideShowWindows：有 page 就是正在放映（Count=1），None 就是没在放。"""

    def __init__(self, page: int | None) -> None:
        self._page = page

    @property
    def Count(self) -> int:
        return 1 if self._page is not None else 0

    def __call__(self, index: int) -> _FakeSlideWindow:
        assert index == 1
        assert self._page is not None
        return _FakeSlideWindow(self._page)


class _FakeSlide:
    def __init__(self, index: int) -> None:
        self.SlideIndex = index


class _FakeEditView:
    def __init__(self, index: int) -> None:
        self.Slide = _FakeSlide(index)


class _FakeEditWindow:
    def __init__(self, index: int) -> None:
        self.View = _FakeEditView(index)


class _FakePresentation:
    def __init__(self, path: str) -> None:
        self.FullName = path


class FakeApp:
    """一个假的演示软件实例。dead=True 时取任何属性都炸（模拟实例已关）。"""

    def __init__(
        self,
        *,
        page: int | None = None,
        edit_page: int | None = None,
        file: str | None = None,
        dead: bool = False,
    ) -> None:
        self._dead = dead
        self._page = page
        self._edit_page = edit_page
        self._file = file

    def _alive(self) -> None:
        if self._dead:
            raise ComFail("实例已经关了")

    @property
    def SlideShowWindows(self) -> _FakeShowWindows:
        self._alive()
        return _FakeShowWindows(self._page)

    @property
    def ActiveWindow(self) -> _FakeEditWindow:
        self._alive()
        if self._edit_page is None:
            raise ComFail("没有编辑窗口")
        return _FakeEditWindow(self._edit_page)

    @property
    def ActivePresentation(self) -> _FakePresentation:
        self._alive()
        if self._file is None:
            raise ComFail("没有打开的课件")
        return _FakePresentation(self._file)

    @property
    def Presentations(self) -> Any:
        self._alive()
        if self._file is None:
            raise ComFail("没有打开的课件")
        return lambda index=1: _FakePresentation(self._file)


@pytest.fixture
def rot(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, FakeApp]]:
    """假的“正在运行名单”：往里放什么名字，GetActiveObject 就能挂上什么。"""
    show._apps.clear()
    registered: dict[str, FakeApp] = {}

    def get_active_object(name: str) -> FakeApp:
        if name not in registered:
            raise ComFail(f"{name} 没有在跑")
        return registered[name]

    monkeypatch.setattr(show.win32com.client, "GetActiveObject", get_active_object)
    yield registered
    show._apps.clear()


def test_only_powerpoint_name_still_works(rot: dict[str, FakeApp]) -> None:
    """只装一家、只认 PowerPoint 注册名：老路不能丢。"""
    rot["PowerPoint.Application"] = FakeApp(page=16, file=r"C:\课\函数的极限.pptx")
    assert show.current_page() == 16
    assert show.current_file().endswith("函数的极限.pptx")
    assert show.editing_page() is None


def test_page_zero_is_not_a_page(rot: dict[str, FakeApp]) -> None:
    """切页动画那一瞬返回 0：当读不到，绝不能拿 0 当页码。"""
    rot["PowerPoint.Application"] = FakeApp(page=0, file=r"C:\课\a.pptx")
    assert show.current_page() is None


def test_both_running_listen_to_the_presenting_one(rot: dict[str, FakeApp]) -> None:
    """两家都开着：WPS 在放映、PowerPoint 闲着——页码和课件都得听 WPS 的。

    这条在旧代码（只认一个名字、挂上谁算谁）上必红。
    """
    rot["PowerPoint.Application"] = FakeApp(page=None, file=r"C:\课\上一节.pptx")
    rot["KWPP.Application"] = FakeApp(page=16, file=r"C:\课\这一节.pptx")
    assert show.current_page() == 16
    assert show.current_file().endswith("这一节.pptx")


def test_wps_native_name_alone(rot: dict[str, FakeApp]) -> None:
    """WPS 只注册了自家名字（KWPP）的版本也能问到：两个名字都试。"""
    rot["KWPP.Application"] = FakeApp(page=5, file=r"C:\课\b.pptx")
    assert show.current_page() == 5
    assert show.current_file().endswith("b.pptx")


def test_neither_presenting_first_with_file_wins(rot: dict[str, FakeApp]) -> None:
    """两家都开着但都没在放映：按老顺序，谁开着课件听谁的。"""
    rot["PowerPoint.Application"] = FakeApp(page=None, file=r"C:\课\编辑中.pptx")
    rot["KWPP.Application"] = FakeApp(page=None, file=r"C:\课\另一份.pptx")
    assert show.current_page() is None
    assert show.current_file().endswith("编辑中.pptx")


def test_editing_page_falls_through_to_the_next_app(rot: dict[str, FakeApp]) -> None:
    """PowerPoint 没开课件答不上，换 WPS 答编辑页和课件。"""
    rot["PowerPoint.Application"] = FakeApp(page=None)
    rot["KWPP.Application"] = FakeApp(page=None, edit_page=7, file=r"C:\课\b.pptx")
    assert show.editing_page() == 7
    assert show.current_file().endswith("b.pptx")


def test_dead_app_is_dropped_and_reattached(
    rot: dict[str, FakeApp], monkeypatch: pytest.MonkeyPatch
) -> None:
    """挂上的实例关了：踢掉，下一轮重新找，找到新实例接着用。"""
    calls: list[str] = []
    real_get = show.win32com.client.GetActiveObject

    def counting_get(name: str) -> FakeApp:
        calls.append(name)
        return real_get(name)

    monkeypatch.setattr(show.win32com.client, "GetActiveObject", counting_get)
    dying = FakeApp(page=16, file=r"C:\课\a.pptx")
    rot["PowerPoint.Application"] = dying
    assert show.current_page() == 16

    dying._dead = True                      # 老师把 PowerPoint 关了
    assert show.current_page() is None      # 属性炸了被踢掉
    fresh = FakeApp(page=3, file=r"C:\课\a.pptx")
    rot["PowerPoint.Application"] = fresh   # 老师又打开了
    assert show.current_page() == 3         # 重新挂上，页码跟上了
    assert len(calls) >= 2                  # 确认真的重新 GetActiveObject 过


def test_nothing_running_returns_none(rot: dict[str, FakeApp]) -> None:
    assert show.current_page() is None
    assert show.current_file() is None
    assert show.editing_page() is None


# ---------- snapshot：文件、页码、放映态一套读，必须同源 ----------


def test_snapshot_pairs_file_with_page_from_the_same_app(rot: dict[str, FakeApp]) -> None:
    """双开两份：甲在放映、乙在编辑。三样都得来自甲——

    旧的三次独立读会把乙的文件配甲的页码，从此答的全是另一份的页。
    """
    rot["PowerPoint.Application"] = FakeApp(
        page=None, edit_page=2, file=r"C:\课\旧课件.pptx"
    )
    rot["KWPP.Application"] = FakeApp(page=16, file=r"C:\课\新课件.pptx")
    file, page, showing = show.snapshot()
    assert file.endswith("新课件.pptx")
    assert page == 16
    assert showing is True


def test_snapshot_falls_back_to_editing_when_no_show(rot: dict[str, FakeApp]) -> None:
    rot["PowerPoint.Application"] = FakeApp(page=None, edit_page=3, file=r"C:\课\c.pptx")
    file, page, showing = show.snapshot()
    assert file.endswith("c.pptx")
    assert page == 3
    assert showing is False


def test_snapshot_nothing_open(rot: dict[str, FakeApp]) -> None:
    rot["PowerPoint.Application"] = FakeApp(page=None)
    assert show.snapshot() == (None, None, False)


def test_snapshot_skips_page_zero(rot: dict[str, FakeApp]) -> None:
    """切页动画瞬间的 0 不当页码；没别人在放时落到编辑分支，下一轮轮询修正。"""
    rot["PowerPoint.Application"] = FakeApp(page=0, edit_page=4, file=r"C:\课\d.pptx")
    _file, page, showing = show.snapshot()
    assert page == 4
    assert showing is False


# ---------- poll：对方忙不是"课件关了" ----------


def test_a_busy_presentation_is_not_mistaken_for_a_closed_one(monkeypatch) -> None:
    """对方忙时这一拍问不出来：poll 返回 None，调用方保留上一次读数。

    2026-11-03 线上现场：打开课件那几秒 COM 一直打回来，旧路径每 0.4 秒
    硬读一次，faulthandler 跟着 dump 全部线程，最后访问违例把进程带走。
    """
    show.reset()
    calls: list[int] = []

    def rejected():
        calls.append(1)
        raise ComFail("call rejected")

    monkeypatch.setattr(show, "snapshot", rejected)
    assert show.poll() is None
    assert show.poll() is None              # 退让期内不去再敲一个正忙的实例
    assert len(calls) == 1
    show.reset()


def test_poll_passes_a_reading_through_and_reports_a_really_closed_deck(
    rot: dict[str, FakeApp],
) -> None:
    """真读到的照常给；课件关了是"关了"，不是"忙"。"""
    show.reset()
    rot["PowerPoint.Application"] = FakeApp(page=3, edit_page=3, file=r"D:\课\甲.pptx")
    assert show.poll() == (r"D:\课\甲.pptx", 3, True)

    show.reset()
    rot["PowerPoint.Application"] = FakeApp()
    assert show.poll() == (None, None, False)
