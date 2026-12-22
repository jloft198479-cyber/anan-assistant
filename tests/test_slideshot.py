"""幻灯片整页导出：只能借用老师已经打开的课件，绝不启动或退出办公软件。"""

from __future__ import annotations

from pathlib import Path

from digital_human import slideshot


class _Deck:
    def __init__(self) -> None:
        self.closed = 0

    def Close(self) -> None:
        self.closed += 1


class _Presentations:
    def __init__(self, deck: _Deck | None, path: Path) -> None:
        self._deck = deck
        self._path = path
        self.Count = 1 if deck is not None else 0

    def __call__(self, index: int):
        if self._deck is None:
            raise IndexError(index)
        item = type(
            "Item",
            (),
            {"FullName": str(self._path), "Close": self._deck.Close},
        )()
        return item

    def Open(self, *args, **kwargs):  # pragma: no cover - 测试必须保证没人调用
        raise AssertionError("不替老师打开课件")


class _App:
    def __init__(self, deck: _Deck | None, path: Path) -> None:
        self.Presentations = _Presentations(deck, path)
        self.quit_calls = 0

    def Quit(self) -> None:  # pragma: no cover - 测试必须保证没人调用
        self.quit_calls += 1


class _Com:
    def __init__(self, app: _App | None) -> None:
        self.app = app
        self.dispatch_calls = 0

    def GetActiveObject(self, progid: str):
        if self.app is None:
            raise RuntimeError("没有运行中的实例")
        return self.app

    def DispatchEx(self, progid: str):  # pragma: no cover
        self.dispatch_calls += 1
        raise AssertionError("不许自行启动 PowerPoint/WPS")


def test_an_already_open_deck_is_borrowed_and_not_closed(tmp_path: Path) -> None:
    path = tmp_path / "课件.pptx"
    path.write_bytes(b"x")
    deck = _Deck()
    app = _App(deck, path)
    shooter = slideshot.SlideShooter(path)

    # 只验 COM 对象的借用与释放，不初始化真实 Office。
    shooter._attach(_Com(app))
    assert shooter.ok is True
    shooter._close()

    assert deck.closed == 0
    assert app.quit_calls == 0
    assert not hasattr(shooter, "_launched")
    assert not hasattr(shooter, "_opened")


def test_a_missing_office_instance_returns_without_launching(tmp_path: Path) -> None:
    path = tmp_path / "课件.pptx"
    path.write_bytes(b"x")
    shooter = slideshot.SlideShooter(path)
    com = _Com(None)

    shooter._attach(com)

    assert shooter.ok is False
    assert com.dispatch_calls == 0
