"""分层窗口的层叠规矩：挪位置不许顺手改层叠顺序。

条每帧都跟着角色挪一次，`SetWindowPos` 不写 `SWP_NOZORDER` 就等于每 60ms
把自己抬到最前——后来创建的打字框永远被它压在下面，看得见代码找不出原因。
"""

from __future__ import annotations

from digital_human.avatar import window as W


def test_moving_a_window_never_changes_its_z_order(monkeypatch) -> None:
    win = W.LayeredWindow(20, 20, 0, 0, "zorder-probe", quit_on_destroy=False)
    seen: list[int] = []
    try:
        monkeypatch.setattr(
            W._user32,
            "SetWindowPos",
            lambda *args: (seen.append(args[6]), 1)[1],
        )
        win.move(40, 40)
    finally:
        win.destroy()

    assert seen, "move 应该真的去挪窗口"
    assert seen[0] & W.SWP_NOZORDER, "挪位置不能把窗口提到最前"
    assert (win.x, win.y) == (40, 40)


def test_moving_to_the_same_spot_is_a_no_op(monkeypatch) -> None:
    """每帧都拿同一个坐标来挪：没动就别调 SetWindowPos（N4）。"""
    win = W.LayeredWindow(20, 20, 0, 0, "same-spot-probe", quit_on_destroy=False)
    calls: list[tuple] = []
    try:
        monkeypatch.setattr(W._user32, "SetWindowPos", lambda *args: calls.append(args) or 1)
        win.move(0, 0)
        assert calls == []
        win.move(30, 30)
        assert len(calls) == 1
    finally:
        win.destroy()
