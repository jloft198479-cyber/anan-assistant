"""右键菜单的位置：副屏上不许被拽回主屏（D5）。"""

from __future__ import annotations

from digital_human import ui


class _FakeWindow:
    def __init__(self, width, height, x, y, name, **kw) -> None:
        self.width = width
        self.height = height
        self.x = x
        self.y = y
        self.name = name
        self.on_click = None
        self.pushed = 0

    def set_hit_map(self, mask) -> None:
        pass

    def push(self, image) -> None:
        self.pushed += 1

    def destroy(self) -> None:
        pass


def test_context_menu_stays_on_the_monitor_under_the_cursor(monkeypatch) -> None:
    """副屏在主屏左边（坐标为负）：菜单得贴着光标展开，不能被拽回主屏（D5）。"""
    made: list[_FakeWindow] = []
    monkeypatch.setattr(ui, "work_area_at", lambda _x, _y: (-1920, 0, 0, 1040))
    monkeypatch.setattr(
        ui, "LayeredWindow",
        lambda w, h, x, y, name, **kw: made.append(_FakeWindow(w, h, x, y, name)) or made[-1],
    )
    menu = ui.PopupMenu((("设置…", "settings"), ("关于", "about")), 1.0)

    menu.show_at(-100, 900)

    win = made[0]
    assert win.x <= -100 or win.x + win.width <= 0, "菜单跑到主屏去了"
    assert win.x >= -1920 and win.x + win.width <= 0
    assert 0 <= win.y and win.y + win.height <= 1040
