"""打字窗：回车发送、Esc 收起、空着不发。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import pytest

from digital_human import ask_ui
from digital_human.ask_ui import (
    VK_ESCAPE,
    VK_RETURN,
    WM_KEYDOWN,
    AskBox,
    _place_box,
    _user32,
)


def test_show_near_uses_the_placement_instead_of_writing_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """算好位置得真用在窗口上：把 `_place_box` 的结果丢掉，窗口就回主屏（D5）。

    只测 `_place_box` 锁不住"谁调用它"——这条专门盯接线。
    """
    monkeypatch.setattr(ask_ui, "_place_box", lambda *_a, **_kw: (1234, 567))
    box = AskBox(0, lambda _text: None, 1.0)
    try:
        box.show_near(100, 100, 500, 400)
        rect = wintypes.RECT()
        assert _user32.GetWindowRect(box._hwnd, ctypes.byref(rect))
        assert (rect.left, rect.top) == (1234, 567)
    finally:
        if box.alive:
            box.close()


def _box(sent: list[str], hint: str = "") -> AskBox:
    box = AskBox(0, sent.append, 1.0, hint)
    box.show_near(100, 100, 500, 400)
    return box


def test_enter_sends_trimmed_text_and_closes() -> None:
    sent: list[str] = []
    box = _box(sent)
    try:
        box.set_text("  这一页的重点是什么？ ")
        _user32.SendMessageW(box.edit, WM_KEYDOWN, VK_RETURN, 0)
        assert sent == ["这一页的重点是什么？"]
        assert not box.alive
    finally:
        if box.alive:
            box.close()


def test_escape_closes_without_sending() -> None:
    sent: list[str] = []
    box = _box(sent)
    try:
        box.set_text("还没想好")
        _user32.SendMessageW(box.edit, WM_KEYDOWN, VK_ESCAPE, 0)
        assert sent == []
        assert not box.alive
    finally:
        if box.alive:
            box.close()


def test_empty_enter_keeps_the_box_open() -> None:
    """空着按回车当没按：窗口留着，老师可以接着打。"""
    sent: list[str] = []
    box = _box(sent)
    try:
        _user32.SendMessageW(box.edit, WM_KEYDOWN, VK_RETURN, 0)
        assert sent == []
        assert box.alive
    finally:
        if box.alive:
            box.close()


def test_opening_from_a_recognition_failure_can_explain_itself() -> None:
    box = AskBox(0, lambda text: None, 1.0, "没听清？在这儿打字问也一样。")
    assert box._hint == "没听清？在这儿打字问也一样。"


def test_typing_box_stays_on_the_secondary_monitor() -> None:
    """副屏在主屏左边（坐标为负）：打字框得留在那块屏上，不许被拽回主屏（D5）。"""
    left, top = _place_box(
        -1000, 900, 240, 120, 460, 136,
        (-1920, 0, 0, 1040), gap=10, edge=8,
    )

    assert left >= -1920 + 8
    assert left + 460 <= -8
    assert top >= 8 and top + 136 <= 1040


def test_typing_box_flips_below_when_the_monitor_top_is_in_the_way() -> None:
    """副屏挂在主屏上方（上沿为负）：上面放不下就翻到桌宠下面，别切掉一半。"""
    _, top = _place_box(
        -1000, -1060, 240, 120, 460, 136,
        (-1920, -1080, 0, 0), gap=10, edge=8,
    )

    assert top >= -1060 + 120, "应该翻到桌宠下方"
    assert top + 136 <= -8
