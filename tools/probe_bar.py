"""P4 实测：短条 + 输入框（没有面板、没有发送箭头），外带命令候选窗。

验的是用户当场能看见的几件事：
1. 条缩到 260px，点箭头只多一条输入框，条本身不长高；
2. 输入框贴着条、位置跟着朝上/朝下翻；
3. 打 `/` 候选窗弹在输入框旁边，不抢前台，也不默认选中第一条；
4. `↑↓` 换项、`Esc` 只关列表、`Enter` 回填并交出去；
5. 鼠标直接点候选行就能执行，且键盘焦点还留在输入框；
6. 回车（input.submit）能发出去。

用法（项目 venv 里）：
    .venv\\Scripts\\python.exe tools\\probe_bar.py
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes as wt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np
from PIL import Image

from digital_human.avatar.window import (
    BI_RGB,
    BITMAPINFO,
    BITMAPINFOHEADER,
    DIB_RGB_COLORS,
    dpi_aware,
    pump_messages,
)
from digital_human.bar import (
    BAR_H,
    BAR_W,
    ChatBar,
    input_field,
)
from digital_human.bar import (
    WIN_H as _WIN_H,
)
from digital_human.bar import (
    WIN_W as _WIN_W,
)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_SETTEXT = 0x000C
LB_GETCOUNT = 0x018B
LB_GETCURSEL = 0x0188
LB_GETITEMRECT = 0x0198
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
LB_GETTEXTLEN = 0x018A
LB_GETTEXT = 0x0189
SW_SHOWNORMAL = 1
VK_DOWN = 0x28
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
SRCCOPY = 0x00CC0020

_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.IsWindowVisible.restype = wt.BOOL
_user32.IsWindowVisible.argtypes = [wt.HWND]
_user32.FindWindowExW.restype = wt.HWND
_user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
_user32.GetForegroundWindow.restype = wt.HWND
_user32.WindowFromPoint.restype = wt.HWND
_user32.WindowFromPoint.argtypes = [wt.POINT]
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.mouse_event.argtypes = [
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t,
]
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.GetDC.restype = wt.HDC
_user32.GetDC.argtypes = [wt.HWND]
_user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi32.CreateDIBSection.restype = wt.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
]
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.BitBlt.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
]
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [wt.HDC]


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wt.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _grab(x: int, y: int, w: int, h: int) -> Image.Image:
    screen = _user32.GetDC(None)
    mem = _gdi32.CreateCompatibleDC(screen)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bits = ctypes.c_void_p()
    hbmp = _gdi32.CreateDIBSection(
        screen, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
    )
    old = _gdi32.SelectObject(mem, hbmp)
    _gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, SRCCOPY)
    buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)
    pixels = np.frombuffer(buf, np.uint8).reshape(h, w, 4)
    image = Image.fromarray(pixels[:, :, 2::-1]).copy()
    _gdi32.SelectObject(mem, old)
    _gdi32.DeleteObject(hbmp)
    _gdi32.DeleteDC(mem)
    _user32.ReleaseDC(None, screen)
    return image


def _fake_screen() -> int:
    _user32.CreateWindowExW.restype = wt.HWND
    _user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    hwnd = _user32.CreateWindowExW(
        0, "STATIC", "假放映窗（PPT）", 0x00CF0000,
        600, 160, 360, 240, None, None, None, None,
    )
    _user32.ShowWindow(hwnd, SW_SHOWNORMAL)
    return hwnd


def _items(child: int) -> list[str]:
    count = int(_user32.SendMessageW(child, LB_GETCOUNT, 0, 0))
    rows: list[str] = []
    for index in range(count):
        length = int(_user32.SendMessageW(child, LB_GETTEXTLEN, index, 0))
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.SendMessageW(
            child, LB_GETTEXT, index, ctypes.cast(buffer, ctypes.c_void_p).value
        )
        rows.append(buffer.value)
    return rows


def _type(field, text: str) -> None:
    _user32.SendMessageW(
        field.edit, WM_SETTEXT, 0,
        ctypes.cast(ctypes.create_unicode_buffer(text), ctypes.c_void_p).value,
    )
    pump_messages()


def _click_row(child: int, index: int, between=None) -> bool:
    """真点一下 LISTBOX 的第 index 行：移动光标、按下、松开。

    直接 SendMessage 假点击不行——LISTBOX 要真的按键状态才肯改选中的行，
    所以这里走系统输入，和老师用鼠标是同一条路。返回前台窗口有没有被抢走。

    `between` 在按下和松开之间跑：真机上人点一下要几十毫秒，条每帧都跟着
    桌宠重摆一次。不在中间跑帧，就测不出"重摆把选中拨回去"这一类问题。
    """
    rect = wt.RECT()
    _user32.SendMessageW(
        child, LB_GETITEMRECT, index, ctypes.cast(ctypes.byref(rect), ctypes.c_void_p).value
    )
    point = wt.POINT(rect.left + 20, rect.top + (rect.bottom - rect.top) // 2)
    _user32.ClientToScreen(child, ctypes.byref(point))
    old = wt.POINT()
    _user32.GetCursorPos(ctypes.byref(old))
    before_fg = _user32.GetForegroundWindow()
    _user32.SetCursorPos(point.x, point.y)
    _user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    # 注入的鼠标要走系统输入线程，等列表真的选中这一行再往下走
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        pump_messages()
        if int(_user32.SendMessageW(child, LB_GETCURSEL, 0, 0)) == index:
            break
        time.sleep(0.01)
    if between is not None:
        between()
    _user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    # 真机的消息循环一直在跑；探针只在需要时泵，消息偶尔会晚一拍到。
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        pump_messages()
        time.sleep(0.01)
    _user32.SetCursorPos(old.x, old.y)
    return _user32.GetForegroundWindow() == before_fg


def main() -> None:
    dpi_aware()
    bar = ChatBar()
    bar.attach(0, 0)
    submitted: list[str] = []
    bar.on_submit = submitted.append

    bar.follow(300, 100, 282, 317, screen_h=2000)
    bar.toggle()
    bar.follow(300, 100, 282, 317, screen_h=2000)
    pump_messages()

    # 键盘交给输入框：那一圈边应当当场亮起来（金＝它在响应）
    bar._input.focus()
    pump_messages()
    print(f"聚焦：输入框金边 {bar._typing} → {'PASS' if bar._typing else 'FAIL'}")

    bx, by, br, bb = _rect(bar.hwnd)
    ix, _iy, ir, ib = _rect(bar._input.hwnd)
    _fx, _fy, fw, fh = input_field()
    print(f"条 {br - bx}×{bb - by}（胶囊 {BAR_W}×{BAR_H}），输入框 {ir - ix}×{ib - _iy}；"
          f"输入框槽 {(ix - bx, _iy - by)} → "
          f"{'PASS' if (br - bx, bb - by) == (_WIN_W, _WIN_H) and (fw, fh) == (ir - ix, ib - _iy) else 'FAIL'}")

    down_shot = ROOT / "screenshots" / "bar-input.png"
    _grab(bx - 8, by - 8, (br - bx) + 16, (bb - by) + 16).save(down_shot)

    # 打 `/`：候选窗贴着输入框，不抢前台。命令只剩 /重来 一条（/清空 已砍 D34）；
    # 只打 / 不选中（防误触的既有规矩），打了字、过滤后只剩一条才自动选中。
    fake = _fake_screen()
    _user32.SetForegroundWindow(fake)
    _type(bar._input, "/")
    pump_messages()
    popup = bar._popup
    child = _user32.FindWindowExW(popup.hwnd, None, "LISTBOX", None) if popup else 0
    rows = _items(child) if child else []
    _gx, gy, _gr, gb = _rect(popup.hwnd) if popup and popup.hwnd else (0, 0, 0, 0)
    selected = int(_user32.SendMessageW(child, LB_GETCURSEL, 0, 0)) if child else -1
    before_fg = _user32.GetForegroundWindow()
    time.sleep(0.1)
    pump_messages()
    after_fg = _user32.GetForegroundWindow()
    print(f"打 /：项 {rows}，默认选中 {selected}，候选窗顶 {gy} > 输入框顶 {_iy}，"
          f"前台 {before_fg}→{after_fg} → "
          f"{'PASS' if rows == ['/重来'] and selected == -1 and gy > _iy and before_fg == after_fg else 'FAIL'}")

    bar._on_key(VK_DOWN)
    bar._on_key(VK_DOWN)
    # 只剩一条：从没选中起步，第一下 ↓ 选中第 0 项、第二下循环回它自己
    selected = int(_user32.SendMessageW(child, LB_GETCURSEL, 0, 0)) if child else -1
    cmd_shot = ROOT / "screenshots" / "bar-cmd.png"
    _grab(bx - 8, by - 8, (br - bx) + 16, (gb - by) + 16).save(cmd_shot)
    bar._on_key(VK_ESCAPE)
    hidden = not _user32.IsWindowVisible(popup.hwnd) if popup and popup.hwnd else True
    print(f"↑↓/Esc：两下 ↓ 高亮第 {selected} 项（单条应为 0）、Esc 收起={hidden} → "
          f"{'PASS' if selected == 0 and hidden else 'FAIL'}")

    _type(bar._input, "/重")
    pump_messages()
    bar._on_key(VK_RETURN)
    pump_messages()
    print(f"回车执行：交给桌宠 {submitted} → {'PASS' if submitted == ['/重来'] else 'FAIL'}")

    # 鼠标直接点候选行：点那一条「/重来」就该执行它，焦点还留在输入框。
    # 按下和松手之间按真机节奏跑几帧——每帧都会重摆候选窗。系统在"按下"时就
    # 换好了选中项、却要到"松手"后才发通知，所以这几帧里高亮必须原样留着。
    during: list[int] = []
    _type(bar._input, "/")
    pump_messages()
    child = _user32.FindWindowExW(popup.hwnd, None, "LISTBOX", None) if popup else 0

    def frames() -> None:
        for _ in range(3):
            bar.follow(300, 100, 282, 317, screen_h=2000)
            pump_messages()
        during.append(int(_user32.SendMessageW(child, LB_GETCURSEL, 0, 0)))

    before_click = len(submitted)
    kept_fg = _click_row(child, 0, between=frames)
    still_typing = bar._typing
    kept_row = during[-1] if during else -1
    print(f"点候选：交给桌宠 {submitted[before_click:]}, 重摆后高亮仍是第 {kept_row} 行（应为 0）, "
          f"输入框收起了候选 {not bar._cmd_items}, 键盘还在输入框 {still_typing}, "
          f"前台没被抢 {kept_fg} → "
          f"{'PASS' if submitted[before_click:] == ['/重来'] and kept_row == 0 and not bar._cmd_items and still_typing and kept_fg else 'FAIL'}")

    _type(bar._input, "你好")
    bar._input.submit()
    pump_messages()
    print(f"回车发送：交给桌宠 {submitted[-1:]}, 输入框剩 {bar._input.text()!r} → "
          f"{'PASS' if submitted[-1:] == ['你好'] and bar._input.text() == '' else 'FAIL'}")

    # 收起；贴屏幕底时输入条翻到条上面
    bar.toggle()
    bar.follow(300, 600, 282, 317, screen_h=1000)
    bar.toggle()
    bar.follow(300, 600, 282, 317, screen_h=1000)
    pump_messages()
    _ix2, _iy2, _ir2, ib2 = _rect(bar._input.hwnd)
    bar_top = 600 + 317 - 2
    print(f"贴底朝上：方向 {bar._orient}，输入框底 {ib2} ≤ 条顶 {bar_top} → "
          f"{'PASS' if bar._orient == 'up' and ib2 <= bar_top else 'FAIL'}")

    print(f"截图：{down_shot.relative_to(ROOT)}、{cmd_shot.relative_to(ROOT)}")

    bar.close()
    _user32.DestroyWindow(fake)


if __name__ == "__main__":
    main()
