"""桌宠窗口：Win32 分层窗口，逐像素透明，可拖动、可缩放。

2026-10-24 从 tkinter 色键窗口迁到 `UpdateLayeredWindow`。色键方案有三个死结，
补丁打不掉：

1. 色键只认"恰好等于键色"的像素，半透明边缘一律画不出来，只能二值化成硬边；
2. 改窗口尺寸会重新合成，中间那一帧露出窗口背景刷——就是那块矩形黑框；
3. `PhotoImage` 是 Tk 侧对象，销毁瞬间 item 的 `-image` 指向空，画面空一帧。

（旧注释写过"本机 UpdateLayeredWindow 始终不落像素"，实测推翻：那是与 Tk 窗口
混用时的现象。独立进程 + 正确的 DIB 段创建后工作正常。）

窗口尺寸固定 = 逻辑尺寸 × MAX_SCALE，缩放只改缓冲里的绘制，永不 resize 窗口，
所以不存在"改尺寸→重新合成"的空窗期。

形象来自 `web/assets/characters/<name>/frames`，与网页版共用同一套素材。
窗口下半部分是状态胶囊 + 说话按钮，页码来自正在放映的 PowerPoint/WPS（见 show.py）。
"""

from __future__ import annotations

import ctypes
import math
import os
import queue
import sys
import threading
import time
from ctypes import wintypes as wt
from pathlib import Path
from typing import Any

import numpy as np

from . import commands, dropbox, tags
from .avatar import AvatarAnimator, AvatarError, AvatarPack, load_pack
from .avatar.library import avatar_dir
from .avatar.scene import Layout, Scene, fit_text_middle
from .avatar.window import (
    WM_APP_WAKE,
    LayeredWindow,
    cursor_pos,
    dpi_aware,
    screen_size,
    virtual_screen_rect,
    window_scale,
)
from .bar import ChatBar
from .config import (
    DEFAULT_AVATAR,
    Settings,
    apply_setting_changes,
    data_dir,
    data_location_notice,
    describe_settings,
    hotkey_label,
    load_window_position,
    log,
    needs_restart,
    platform_problem,
    save_window_position,
    take_key_moved_notice,
    take_legacy_books_notice,
)
from .providers.base import ProviderError
from .session import Session
from .sound import SoundKit
from .ui import PopupMenu, key_down, message_box, mods_down
from .version import __version__
from .voice import PetVoice

TITLE = "anan助教"
TICK_S = 0.06          # 动画帧间隔，约 16fps。呼吸位移每帧都在变，再快没意义
FAST_TICK_S = 0.02     # 金圈脉冲、抽屉开合时临时提到 50fps：这两件事只活几百毫秒
MIN_SCALE = 0.6
MAX_SCALE = 2.0
MARGIN_X = 40
MARGIN_Y = 90

# 语气 → 一张脸。鼓励/提醒的素材只有一张图，说话时换脸嘴就不动了，
# 所以说话照旧用说话帧，说完再把这层表情露出来。
TONE_FACES = {"鼓励": "happy", "提醒": "sad"}
FACE_HOLD_S = 2.5
# 说话中换整图的封顶时长：整图路线下嘴会跟着定格，3.5 秒的抬手手势在说话中
# 就是"嘴冻住 3.5 秒"，比手势本身还显眼。0.7 秒这个量级人眼不觉。
OVERRIDE_HOLD_MAX_S = 1.2
# 有些状态在形象包里没有独立图，但语义上就是同一件事。
# transcribing（松手后到识别完的那一小段）没有单独的脸，不并进 thinking 就会
# 闪回待机一下，看着像"刚才那下没反应"。
STATE_ALIAS = {"transcribing": "thinking"}
STRETCH_AFTER_S = 90.0   # 一直没人理多久，才伸个懒腰（短了像多动症，长了像雕像）
STRETCH_HOLD_S = 2.5
BYE_HOLD_S = 0.7         # 退出前留这么久，让"收工"这个动作看得见
QUIT_ARM_S = 5.0         # `/退出` 要连输两次：第一次只提醒，这么久内再来一次才真关
BOUNCE_S = 0.2         # 投课件松手那一下的轻弹
DRAG_HINT_S = 8 * 60   # 空闲时多久提一句「这一课要用的都可以拖给我」：一节课几次，不刷屏
TAGS_REFRESH_S = 1.0   # 标签条多久对一次清单（兜底：主要变化点都当场刷过了）
ABSORB_PX = 150        # 吸附半径：光标离小人这么近松手，文件就得被接住（≈4cm，取中间值，差一两厘米没关系）
# 接住范围里要铺一层肉眼看不见的底色（4/255 ≈ 1.6%）：OLE 的 DoDragDrop 靠
# WindowFromPoint 找窗口，分层窗口它只认真 alpha，不认 WM_NCHITTEST——
# 底色为 0 的话，文件会穿过小人落到背后的 WPS/浏览器上。
ABSORB_FLOOR = 4
DRAG_HINT = "松手，我收下"
ABSORB_POLL_S = 0.2    # 吸附轮询间隔：比一次普通点击短，点击才不会被套进去
ABSORB_LINGER_S = 1.0  # 拖出去之后盘再多留这么久，手抖一下不至于立刻掉
ABSORB_MOVE_PX = 8     # 按下后至少挪这么远才算"在拖"：原地单击不算，点击不丢

MUTEX_NAME = "Local\\DigitalHumanPet"
ERROR_ALREADY_EXISTS = 183
_mutex_handle: int | None = None
_USER32 = ctypes.WinDLL("user32", use_last_error=True)


def acquire_single_instance(name: str = MUTEX_NAME) -> bool:
    """同一登录会话只留一只桌宠。第二次启动返回 False。

    Local\\ 前缀让它按登录会话隔离：同一台电脑换个人登录，别人也能开自己的。
    拿不到互斥量时宁可多开一只，也别把老师挡在启动之外。
    """
    global _mutex_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


def wake_existing_pet() -> None:
    """第二次双击时，把已经开着的那只提到最前并给个提示。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.restype = wt.HWND
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.PostMessageW.restype = wt.BOOL
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.SetWindowPos.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [
        wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wt.UINT,
    ]
    hwnd = user32.FindWindowW(None, TITLE)
    if not hwnd:
        return
    user32.PostMessageW(hwnd, WM_APP_WAKE, 0, 0)
    user32.SetWindowPos(
        hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010
    )


def start_position(
    width: int,
    height: int,
    screen: tuple[int, int],
    saved: tuple[int, int] | None,
    virtual: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """上次的位置还看得见就回原位，否则回右下角。

    换投影、拔扩展屏之后，旧坐标可能落在不存在的屏幕上——照搬会让人以为程序没启动。
    """
    default = (screen[0] - width - MARGIN_X, screen[1] - height - MARGIN_Y)
    if saved is None:
        return default
    vx, vy, vw, vh = virtual or virtual_screen_rect()
    x, y = saved
    visible_w = min(x + width, vx + vw) - max(x, vx)
    visible_h = min(y + height, vy + vh) - max(y, vy)
    return saved if visible_w >= 120 and visible_h >= 80 else default


def clamp_to_screen(
    x: int,
    y: int,
    width: int,
    height: int,
    virtual: tuple[int, int, int, int] | None = None,
    body: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """把小人可见身体夹回可见桌面里：拖不出屏外消失（防拖丢缺陷 D12），也不被透明画布空边卡住（决策台账 D37）。

    窗口固定按最大缩放分配，默认缩放下四周有大片透明空白；按整窗外框夹会把小人卡在
    离屏幕顶/左各一截的「隐形天花板」上。`body` 是小人图层在窗口里的 `(左, 上, 右, 下)`，
    不传才退回按整窗夹。
    """
    vx, vy, vw, vh = virtual or virtual_screen_rect()
    left, top, right, bottom = body if body is not None else (0, 0, width, height)
    body_w = max(0, right - left)
    body_h = max(0, bottom - top)
    if vw >= body_w:
        x = max(vx - left, min(x, vx + vw - right))
    else:
        x = vx - left
    if vh >= body_h:
        y = max(vy - top, min(y, vy + vh - bottom))
    else:
        y = vy - top
    return x, y


def face_for_tone(tone: str) -> str | None:
    """语气标签翻成形象包里的表情；没有对应表情就不换脸。"""
    return TONE_FACES.get(tone)


def drag_pose(state: str, hot: bool) -> str:
    """拖着文件停在小人身上、还没松手时画哪个表情。

    只在待机时换——正在讲话或回答时表情抢戏，比不动更烦。
    形象包里没有这张图会自动退回 idle（`AvatarPack.group` 的兜底），老形象包不受影响。
    """
    return "drag_hover" if hot and state == "idle" else state


def first_face(available, *names: str) -> str:
    """从候选里挑第一个"形象包真有这张图"的名字；都没有就返回空串（不换脸）。

    形象包是用户自己画的，缺哪张都正常。所以调用方永远按"想要的首选、次选、
    兜底"给一串名字，别写死一个——缺图时退回待机，比报错体面。
    """
    for name in names:
        if name in available:
            return name
    return ""


def _same_path(left: str, right: str) -> bool:
    """两个路径是不是同一个文件。短路径、大小写、软链接都不计较。"""
    from .prep import same_file

    return same_file(str(left), str(right))


class FileLatch:
    """课件文件防抖：一次读不到只是 COM 打个嗝，连续 3 次（约 1.2 秒）才认关闭。

    切页动画瞬间 `CurrentShowPosition` 会返回 0，COM 也可能短暂答不上话。
    只要这一下就把课件撤掉，老师会看到数字人整节课“掉了又挂”。
    换另一份课件不等——那是老师的明确动作，越早切越好。
    """

    def __init__(self, misses_needed: int = 3) -> None:
        self._needed = max(1, misses_needed)
        self._misses = 0
        self._current: str | None = None

    def update(self, file: str | None) -> tuple[bool, str | None]:
        """喂一次读数；返回（是否要通知界面，要通知的文件）。"""
        if file is not None:
            self._misses = 0
            if file != self._current:
                self._current = file
                return True, file
            return False, self._current
        if self._current is None:
            return False, None
        self._misses += 1
        if self._misses < self._needed:
            return False, self._current
        self._current = None
        self._misses = 0
        return True, None


NO_DECK = "还没拖文件 · 拖给我就行"


def _row_intervals(alpha: np.ndarray) -> np.ndarray:
    """每行第一个/最后一个可见像素：(h, 2)，空行记 -1。

    小人的轮廓每行基本就是一段连续区间，拿它算"离小人多远"既准又快。
    """
    on = alpha >= 8
    has = on.any(axis=1)
    first = np.where(has, on.argmax(axis=1), -1)
    last = np.where(has, on.shape[1] - 1 - on[:, ::-1].argmax(axis=1), -1)
    return np.stack([first, last], axis=1).astype(np.int32)


def _silhouette_rows(alpha: np.ndarray, width: int, height: int,
                     top: int, left: int) -> np.ndarray:
    """把人物图层的轮廓搬进整帧坐标：`(h, 2)`，行号对齐窗口，列号已加左边距。

    只描小人自己，不描状态胶囊和提示卡片——它们也是画面，但不是"小人"。
    """
    sub = _row_intervals(alpha)
    rows = np.full((height, 2), -1, np.int32)
    y0 = max(0, top)
    y1 = min(height, top + sub.shape[0])
    if y1 > y0:
        part = sub[y0 - top:y1 - top]
        on = part[:, 0] >= 0
        rows[y0:y1, 0] = np.where(on, part[:, 0] + left, -1)
        rows[y0:y1, 1] = np.where(on, part[:, 1] + left, -1)
    return rows


def _dilate_rows(rows: np.ndarray, radius: int) -> np.ndarray:
    """把轮廓往外胖 radius 像素：吸附盘就是"离小人 radius 以内"整片。"""
    h = len(rows)
    big = 1 << 29
    lo = np.full(h, big, np.int64)
    hi = np.full(h, -big, np.int64)
    ys = np.arange(h)
    for dy in range(-radius, radius + 1, 2):
        w = int(math.sqrt(max(0, radius * radius - dy * dy)))
        src = ys - dy
        ok = (src >= 0) & (src < h)
        band = rows[np.clip(src, 0, h - 1)]
        valid = ok & (band[:, 0] >= 0)
        np.minimum(lo, np.where(valid, band[:, 0] - w, big), out=lo)
        np.maximum(hi, np.where(valid, band[:, 1] + w, -big), out=hi)
    # 盘跑出窗口左边时把起点收到 0：这里一旦记成 -1，下游会当成"这一行
    # 没有可见像素"整行不画，贴边那几行就吸不住文件了。
    first = np.where(hi >= 0, np.maximum(lo, 0), -1)
    last = np.where(hi >= 0, hi, -1)
    out = np.stack([first, last], axis=1).astype(np.int32)
    return np.clip(out, -1, 10 ** 6)


def _dist_to_rows(rows: np.ndarray, x: float, y: float) -> float:
    """光标到小人可见像素的最近距离（像素）。"""
    on = rows[:, 0] >= 0
    if not on.any():
        return 1e9
    ys = np.nonzero(on)[0]
    band = rows[ys]
    dx = np.where(x < band[:, 0], band[:, 0] - x,
                  np.where(x > band[:, 1], x - band[:, 1], 0.0))
    dy = ys - y
    return float(np.sqrt(np.min(dx * dx + dy * dy)))


def _absorb_layer(rows: np.ndarray, width: int, height: int):
    """悬停时的命中蒙版与一块"看不见"的底色层（预乘 RGBA）。

    以前这里会沿着轮廓描一圈暖色亮边。现在小人靠表情（形象包的 `drag_hover`）
    告诉老师"松手就给我"，那圈光晕反而挡脸、还显得假，已经去掉。
    剩下两层都是看不见但必要的：

    - `mask` 铺满 `ABSORB_PX`：给 WM_NCHITTEST 判"松手算不算投给它"
    - `layer` 的 `ABSORB_FLOOR` 底色：给 WindowFromPoint 认窗口（OLE 投放只认真 alpha）
    """
    area = _dilate_rows(rows, ABSORB_PX)
    layer = np.zeros((height, width, 4), np.uint8)
    mask = np.zeros((height, width), np.uint8)
    for y in range(height):
        ax0, ax1 = area[y]
        if ax0 >= 0 and ax1 >= ax0:
            a0 = max(0, min(width - 1, ax0))
            a1 = max(0, min(width - 1, ax1))
            mask[y, a0:a1 + 1] = 255
            layer[y, a0:a1 + 1, 3] = ABSORB_FLOOR
    return layer, mask


def status_label(
    *,
    state: str,
    page: int | None,
    has_file: bool,
    showing: bool,
    deck: str | None = None,
) -> tuple[str, str]:
    """条上常态那行字。第二个值是颜色档（`dim` / `ink` / `gold` / `honey`）。

    `deck` 是课本文件名：有名字就带上（中间省略，头尾都露），老师一眼认得出
    正在讲哪一份；没有名字时退回短句。

    文案这一层照千问改过：**F5 是说明书语言，"等你开讲"是助教语言**。
    "正在说…"这一档整个删了——它开口时那行显示的是它说的话（字幕），
    不是"正在说"三个字。
    """
    name = fit_text_middle(deck, 260, 12) if deck else None
    if state == "listening":
        text, tone = "正在听…", "ink"
    elif state == "thinking":
        text, tone = "我想想…", "gold"
    elif page is None and has_file:
        text, tone = (f"{name} · 等你开讲" if name else "等你开讲"), "dim"
    elif page is None:
        # 刚启动、还没读课件：也能聊，只是没有屏幕可看
        text, tone = NO_DECK, "dim"
    elif showing:
        text, tone = (f"{name} · 第 {page} 页" if name else f"第 {page} 页"), "dim"
    else:
        # 编辑窗口报的是含隐藏页的页码，和放映页不是一回事；带“编辑”二字免得误会
        text = f"{name} · 编辑 · 第 {page} 页" if name else f"编辑 · 第 {page} 页"
        tone = "dim"
    return text, tone


def load_avatar(picked: str) -> tuple[Path, AvatarPack, str]:
    """开局加载形象。用户包坏了就退回内置默认，一个人像的错不该让助教起不来。

    兜底只认内置：同名用户包坏了时再去"用户优先"解析一次，只会回到同一个坏包。
    """
    root = avatar_dir(picked)
    try:
        pack = load_pack(root)
    except (AvatarError, OSError, ValueError, TypeError, IndexError, AttributeError) as exc:
        log(f"形象「{picked}」读取失败：{exc}")
        fallback = avatar_dir(DEFAULT_AVATAR, builtin_only=True)
        note = f"形象「{picked}」读取失败，已临时用默认形象"
        return fallback, load_pack(fallback), note
    log(f"形象就位 {picked}")
    return root, pack, ""


class PetWindow:
    # 半构造（单测里 object.__new__）时也得能问"当前课本是谁"，别炸在属性缺失上
    _session: Session | None = None
    _updating = False
    _voice: Any = None
    _pending_file: str | None = None
    _open_now: tuple[str, ...] = ()
    _file: str | None = None
    _showing = False
    _bar: ChatBar | None = None
    _bar_drop: Any = None
    _avatar_note = ""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # 调试时用环境变量换着看：只在桌宠这一处生效，设置页列表/预览不受影响
        picked = os.environ.get("DIGITAL_HUMAN_AVATAR") or settings.avatar
        self._avatar_root, self._pack, self._avatar_note = load_avatar(picked)
        # 状态音跟着形象包走：包里 sounds/ 有同名 wav 就用它，没有就用合成的那版
        self._sound = SoundKit(self._avatar_root, enabled=settings.sound)
        self._avatar = AvatarAnimator(self._pack)
        self._scene = Scene(self._pack.size, MAX_SCALE)
        self._scale = 1.0
        self._lay: Layout = self._scene.place(1.0)
        self._win: LayeredWindow | None = None

        self._queue: queue.Queue[Any] = queue.Queue()
        self._stop = threading.Event()
        self._updating = False
        self._voice: PetVoice | None = None
        self._pending_file: str | None = None
        self._file: str | None = None
        self._page: int | None = None
        self._showing = False
        self._state = "idle"
        self._notice = ""
        self._notice_until = 0.0
        self._face = ""
        self._face_until = 0.0
        self._busy_at = time.monotonic()   # 上一次"有人在用它"，伸懒腰从这往后算
        self._hello_done = False
        self._quit_at = 0.0
        self._quit_armed = 0.0
        # 没 Key 就先填：这段时间里设置窗必须开着，关掉还没填就退出
        self._waiting_key = False
        # 平台名坏了同样先改：区别是只提示、不退出（右键随时能重选）
        self._waiting_setup = False

        self._text = "通用模式 · 按住就能问"

        self._level = 0.0
        # 绝对响度：口型分档、语流摆动都看它。**None = 没有这个信号**，不是"静音"——
        # 老事件只带 value 不带 rms，填 0.0 会被当成"一直没声音"把嘴锁死；
        # 填 None 才会退回 animator 的老两档退化路径（按 level 开合）。
        self._rms: float | None = None
        self._level_at = 0.0
        self._has_level = False
        self._press_at: tuple[int, int] | None = None
        self._pressing = False
        self._drag_moved = False
        self._last_key: tuple | None = None
        self._fail_count = 0
        self._fail_at = 0.0

        self._dialog: Any = None
        self._menu: PopupMenu | None = None
        self._prep_panel: Any = None
        self._ask_box: Any = None
        # 这一轮已经交给嘴去念的字：拿来和完整答案比，没念完的那段留在条上
        # （念没念出声由条自己判，这里只记「送出去多少」）
        self._answer_spoken = ""
        self._bar = None
        self._dpi = 1.0
        self._hot_down = False
        self._bar_origin: tuple[int, int] | None = None
        # 投课件：文件悬在小人上方时小人换表情，松手轻弹一下
        self._drop_hot = False
        self._drop_handle: Any = None
        self._bounce_until = 0.0
        self._session = Session()
        self._prep_waiting: Any = None   # 语音还没起来时，先攒着的那笔备课
        # 这一轮备课交出去的清单：备完后拿它对桌面，多出来的接着读（D1）
        self._prep_files: list[str] | None = None
        # 开读那一刻桌上有哪些：备完后拿它对，少了的（读的期间被点 × 删掉）要重备
        self._prep_desk: tuple[str, ...] | None = None
        # 刚备完的这一轮读的还是删之前的清单：它的笔记、它的课件都不作数
        self._prep_stale = False
        # 拖入批次序号：扫描在后台线程、谁先扫完不定，但「第一批的第一份成为当前」
        # 认的是拖入顺序——按序号排队落地，不按扫完的先后（2026-12-21 审核 P2-4）
        self._intake_seq = 0
        self._intake_done = 0
        self._intake_held: dict[int, Any] = {}
        self._reprep_wait: Any = None    # 删资料时正在说话：等这一轮答完再重算
        self._tags_at = 0.0              # 上次刷标签条的时刻（一秒一次，够用）
        self._open_now: list[str] = []           # 所有打开着的课件（双开提示用）
        # 吸附：左键按住往小人附近拖时，命中区临时扩成一圈盘，松手就接得住；
        # 平时全透明，桌面点击一点不受影响
        self._absorb = False
        self._sil_rows: np.ndarray | None = None
        self._down_at: tuple[int, int] | None = None
        self._near_at = 0.0
        self._btn_at = 0.0
        self._hint_at = time.monotonic() + DRAG_HINT_S
        # 启动头一秒不认快捷键：老师可能正按着 Ctrl 双击启动，别一上来就开录
        self._hot_from = time.monotonic() + 1.0

    def _open_bar(self, x: int, y: int) -> None:
        """角色脚下那条：独立窗口，位置每帧由 `follow()` 摆正，这里只给个起点。"""
        bar = ChatBar()
        bar.attach(x, y)
        bar.on_press = self._press
        bar.on_release = self._release
        bar.on_toggle = self._toggle_input
        bar.on_submit = self._submit_typed
        bar.on_drag = self._drag_by
        bar.on_drag_done = self._drag_done
        # 语音条上方那一行文件标签：点它换当前、点错号去掉、点「+N」看全单
        bar.on_tag = self._tag_clicked
        bar.on_untag = self._tag_removed
        bar.on_more = self._open_prep_panel
        self._bar = bar
        if bar.hwnd:
            # 条就压在角色脚底正下方，OLE 的 DoDragDrop 只认"真 alpha 的那块窗口"，
            # 光靠小人的吸附盘接不住文件落到条上的那一下。给条挂同一套投放回调，
            # 两个窗口谁接到都走 `_on_files`——不新增第二条判定，只是把洞堵上。
            self._bar_drop, _hot = dropbox.attach(
                bar.hwnd, self._on_drag_state, self._on_files
            )

    def _toggle_input(self) -> None:
        """点一下开、再点一下关，**不等下一帧**。只动输入条，条本身不长高。"""
        bar = self._bar
        if bar is None:
            return
        now = time.monotonic()
        bar.toggle(now)
        bar.tick(now)

    def _body_box(self) -> tuple[int, int, int, int]:
        """小人图层在当前窗口里的 `(左, 上, 右, 下)`，不含透明画布空边（决策台账 D37）。"""
        width = self._win.width if self._win is not None else self._scene.width
        left = (width - self._lay.avatar[0]) // 2
        top = self._lay.avatar_top
        return left, top, left + self._lay.avatar[0], top + self._lay.avatar[1]

    def _drag_by(self, dx: int, dy: int) -> None:
        """拖条＝拖整只。条是它的工牌绳，拽绳子当然连人一起走。"""
        if self._win is None:
            return
        if self._bar_origin is None:
            self._bar_origin = (self._win.x, self._win.y)
        ox, oy = self._bar_origin
        x, y = clamp_to_screen(
            ox + dx, oy + dy, self._win.width, self._win.height, body=self._body_box(),
        )
        self._win.move(x, y)
        if self._bar is not None:
            self._bar.follow(self._win.x, self._win.y, self._win.width, self._win.height)

    def _drag_done(self) -> None:
        self._bar_origin = None
        self._save_position()

    # ---------- 主循环 ----------

    def run(self) -> None:
        dpi_aware()
        sw, sh = screen_size()
        x, y = start_position(
            self._scene.width, self._scene.height, (sw, sh), load_window_position()
        )
        win = LayeredWindow(
            self._scene.width,
            self._scene.height,
            x,
            y,
            TITLE,
        )
        self._win = win
        self._dpi = window_scale(win.hwnd)
        # 开机是白纸一张（D13 退出即清）：先开条，桌上有什么等老师拖进来
        self._open_bar(x, y + win.height)
        self._refresh_tags()
        self._paint_status()
        # 从老版本升上来的老师：书库还在，但入口没了，告诉他直接拖
        legacy = take_legacy_books_notice()
        if legacy:
            self._show_notice(legacy, limit=48, seconds=8)
        moved = take_key_moved_notice()
        if moved:
            self._show_notice(moved, limit=48, seconds=8)
        self._report_startup_notices(win.hwnd)
        win.on_click = self._on_click
        win.on_release = self._on_release
        win.on_move = self._on_move
        win.on_wheel = self._on_wheel
        win.on_right_click = self._on_menu
        win.on_wake = self._on_wake
        win.on_capture_lost = self._on_capture_lost
        # 往小人身上拖文件＝投课件。悬停换表情和松手取路径都走 OLE；
        # 挂不上时退回 WM_DROPFILES（照样能收，只是拖的过程中表情不变）。
        win.on_drop_files = self._on_files
        self._drop_handle, _hot = dropbox.attach(
            win.hwnd, self._on_drag_state, self._on_files
        )

        threading.Thread(target=self._watch, name="pet-show", daemon=True).start()
        # 配置被手改坏（平台名写错）时不能让程序打不开：说清楚该改哪儿，
        # 并把设置窗直接摆到眼前，老师自己重选一家就能用。
        problem = platform_problem(self._settings)
        self._waiting_setup = bool(problem)
        if problem:
            self._show_notice(problem, limit=44, seconds=10)
        # 没有 Key 就没有任何服务可用：与其放一只不会说话的宠物在桌上，
        # 不如直接把设置窗摆出来。填完保存会自动接上语音，没填就退出。
        self._waiting_key = not self._settings.has_brain_key
        if self._waiting_key or self._waiting_setup:
            self._open_settings()
        else:
            threading.Thread(target=self._boot, name="pet-boot", daemon=True).start()
        threading.Thread(target=self._absorb_loop, name="pet-absorb", daemon=True).start()

        next_tick = 0.0
        try:
            while win.pump():
                now = time.monotonic()
                if now >= next_tick:
                    self._tick(now)
                    # 金圈脉冲、抽屉开合这两件事只活几百毫秒，60ms 一帧会看成幻灯片
                    fast = self._bar is not None and self._bar.busy(now)
                    next_tick = now + (FAST_TICK_S if fast else TICK_S)
                time.sleep(0.004)
        finally:
            self._save_position()
            self._close_ui()
            self._stop.set()

    def _report_startup_notices(self, hwnd: int) -> None:
        """更新失败、数据目录换地方：启动时必须让老师看见，不能只写日志。"""
        from .update import take_update_notice

        notices = (take_update_notice(), data_location_notice())
        for text in notices:
            if text:
                message_box(hwnd, text, TITLE, warn=True)

    def _close_ui(self) -> None:
        """先把条收掉，再退角色。

        它不是角色的窗口——不主动关，人点了"退出"以后聊天框还会在屏幕上
        多挂几秒（等进程慢慢收尾），看着就像卡住了。打字框是它的子控件，
        跟着一起走。
        """
        if self._bar is not None:
            self._bar.close()
            self._bar = None

    def _tick(self, now: float) -> None:
        """一帧。这里出错不能让循环退出——pythonw 没有控制台，
        之前一个属性名写错，桌宠就静静定格在那里。

        但到点退出必须独立于帧刷新：哪怕每一帧都出错，老师点退出也得能退
        （复查问题 31 之前，退出判断和 _frame 在同一个 try 里，出错就被跳过）。
        """
        try:
            self._frame(now)
        except Exception as exc:
            self._fail_count += 1
            # 只记第一条会掩盖持续错误（踩过：Image 不可哈希，界面静默空白）。
            # 节流到 5 秒一条，既不刷屏也不会把问题埋掉。
            if now - self._fail_at > 5.0:
                self._fail_at = now
                log(f"界面刷新出错（累计 {self._fail_count} 次）{type(exc).__name__}: {exc}")
        if self._quit_at and now >= self._quit_at and self._win is not None:
            self._quit_at = 0.0
            try:
                self._close_ui()
            except Exception as exc:
                log(f"退出收尾出错 {type(exc).__name__}: {exc}")
            self._win.destroy()

    def _poll_waiting_key(self, now: float) -> None:
        """缺少能开课的条件时：设置窗还开着就等；关掉了还没填 Key，才排一次"收工"。

        平台名写错只提示、不退出：那是能右键重选的配置问题，把人关在门外
        比放一只哑宠物更糟。
        """
        if self._dialog is not None:
            return
        if self._waiting_setup:
            if platform_problem(self._settings):
                return
            self._waiting_setup = False
        if not self._waiting_key:
            return
        if self._settings.has_brain_key:
            self._waiting_key = False
            return
        if not self._quit_at:
            # 只排一次。每帧都往后推的话这一刻永远不来——右键退出和 /退出
            # 也都走这个时间戳，结果整个程序退不掉（2026-10-30 踩过）。
            self._quit_at = now + BYE_HOLD_S

    def _frame(self, now: float) -> None:
        if self._dialog is not None and not self._dialog.alive:
            self._dialog = None
        self._poll_waiting_key(now)
        if self._menu is not None:
            done, action = self._menu.poll(now)
            if done:
                self._menu = None
                self._act(action)
        if self._prep_panel is not None:
            closed, result = self._prep_panel.poll(now)
            if self._prep_panel.take_cancel() and self._voice is not None:
                log("备课框点了取消")
                self._voice.cancel_prepare()
            if result is not None:
                self._apply_prep(result)
            if closed:
                self._prep_panel = None
        if self._ask_box is not None and not self._ask_box.alive:
            self._ask_box = None
        self._poll_hotkey(now)

        try:
            while True:
                self._handle(self._queue.get_nowait())
        except queue.Empty:
            pass

        level = None
        rms: float | None = None
        if self._has_level:
            # 声音停了就别把嘴挂在最后一口，超过 0.25 秒没有新音量就当静音。
            # 绝对响度必须跟着一起归零：只清 level 的话，说完话身子还在按最后一口的响度摆。
            fresh = now - self._level_at < 0.25
            level = self._level if fresh else 0.0
            rms = self._rms if fresh else 0.0   # _rms 是 None 就保持 None，让它退回两档
        # 拖着文件停在小人身上、还没松手：换成形象包的 drag_hover。
        # 包里没有这张图会自动退回 idle（pack.group 的兜底），老形象包不受影响。
        pose_state = drag_pose(self._state, self._absorb or self._drop_hot)
        # 一开机先抬个头打个招呼；只做一次，之后都是待机
        if not self._hello_done:
            self._hello_done = True
            self._flash("hello", "happy", hold=2.0)
            if self._avatar_note:
                self._show_notice(self._avatar_note, limit=40)
        # 一节课里老师大半时间在看课件：太久没人理就伸个懒腰，别一尊雕像杵着
        if self._state != "idle" or self._face or self._notice:
            self._busy_at = now
        elif now - self._busy_at > STRETCH_AFTER_S:
            self._flash("stretch", hold=STRETCH_HOLD_S)
            self._busy_at = now
        if self._face and self._state in ("idle", "listening") and self._face_until:
            if now >= self._face_until:
                self._face = ""
            else:
                pose_state = self._face
        # 投课件松手那一下：笑脸 + 轻轻一跳，让"收下了"看得见
        bounce = 0.0
        if now < self._bounce_until:
            if "happy" in self._pack.states:
                pose_state = "happy"
            phase = 1.0 - (self._bounce_until - now) / BOUNCE_S
            bounce = -math.sin(math.pi * phase) * 10 * self._scale
        pose = self._avatar.pose(pose_state, now, level, rms)
        if self._notice and now >= self._notice_until:
            self._notice = ""
            self._paint_status()
        # 空闲时偶尔提一句能拖东西进来：一节课几次，不打扰正在讲的话
        if now >= self._hint_at:
            self._hint_at = now + DRAG_HINT_S
            if self._state == "idle" and not self._notice and self._dialog is None:
                self._show_notice("这一课要用的都可以拖给我", limit=40)

        assert self._win is not None
        win = self._win
        if self._bar is not None:
            # 删资料时正在说话：等这一轮答完再重算，不掐断半句话
            if self._reprep_wait is not None and self._state != "speaking":
                job, self._reprep_wait = self._reprep_wait, None
                self._reprepare(job)
            if now - self._tags_at >= TAGS_REFRESH_S:
                # 一秒一次够用：清单只在拖入、备课、删掉时变，那几处已经当场刷过；
                # 这一下是兜底——比如老师从别的入口改了课件。
                self._tags_at = now
                self._refresh_tags()
            # 面板高度已经在建面板时按"角色高 − 100"封了顶，条本身不再长高
            self._bar.follow(win.x, win.y, win.width, win.height)
            # 标签要压在人物前面：两个窗口都是 TOPMOST，谁最后置顶谁在上，
            # 人物一拖一放就可能翻上去，这里每帧对一次（顺序对时零成本）
            self._bar.keep_above(win.hwnd)
            self._bar.hint(DRAG_HINT if (self._absorb or self._drop_hot) else "")
            self._bar.tick(now)
        if self._dialog is not None:
            # 设置窗开着时它是老师唯一在操作的那扇：人物和语音条也是
            # TOPMOST，谁抬一下都能盖上来，这里每帧对一次序（对时零成本）
            self._dialog.keep_on_top(
                win.hwnd, self._bar.hwnd if self._bar is not None else 0
            )
        dy = round(pose.dy * self._scale + bounce)   # 呼吸幅度跟着缩放走，放大后不至于像钉死
        # 悬停的反馈交给小人自己的表情（形象包的 drag_hover）＋ 脚边一句话，
        # 不再画光晕。所以 hot 只变一次，不会每帧刷新——以前那圈"呼吸"没了。
        # OLE 报的悬停（_drop_hot，真拖文件进来那一刻就到）和轮询的吸附盘
        # （_absorb，最多晚 200ms）走同一副样子，谁先到都一个样。
        hot = self._absorb or self._drop_hot
        # 画面完全没变就别推：推送会让 DWM 重合成一次，静止时白费。
        # 角度必须进 key：不进的话身子在摆、画面却不动（也会把命中图留在旧姿态上）。
        key = (pose.state, pose.index, dy, self._lay.scale, hot, pose.angle)
        if key == self._last_key:
            return
        self._last_key = key
        frame = self._pack.states[pose.state][pose.index]
        buf = self._scene.render(frame, self._lay, dy, pose.angle)
        alpha = buf[:, :, 3]
        # 轮廓只取小人自己：状态胶囊和脚边卡片都别算进去，否则接住范围会跟着
        # 它们往外扩，老师在旁边一松手也把文件吞了。精灵层现成，单独取它的 alpha。
        # 这里必须和 render 传同一个角度：漏了就成"画面转了、点击区没转"。
        sprite = self._scene.sprite(frame, self._lay, pose.angle)
        rows = _silhouette_rows(sprite[:, :, 3], buf.shape[1], buf.shape[0],
                                self._lay.avatar_top + dy,
                                (buf.shape[1] - self._lay.avatar[0]) // 2)
        self._sil_rows = rows
        if hot:
            layer, mask = _absorb_layer(rows, buf.shape[1], buf.shape[0])
            keep = (255 - alpha).astype(np.uint16)[:, :, None]
            buf = (buf.astype(np.uint16) + layer.astype(np.uint16) * keep // 255
                   ).astype(np.uint8)
            alpha = np.maximum(alpha, mask)
        self._win.set_hit_map(alpha)
        self._win.push(buf)

    # ---------- 吸附 ----------

    def _absorb_loop(self) -> None:
        """200ms 看一眼：左键按住、挪过、又离小人够近 → 把命中区扩成盘。

        三个条件缺一不可：原地单击（没挪）永远不扩，桌面点击才不会被抢。
        轮询跑在这条线上，不占界面线程。
        """
        while not self._stop.is_set():
            self._stop.wait(ABSORB_POLL_S)
            now = time.monotonic()
            down = bool(_USER32.GetAsyncKeyState(0x01) & 0x8000)
            if down:
                self._btn_at = now
            if not down:
                self._down_at = None
                # 松手后多留 0.3 秒：OLE 的 Drop 要在松手那一瞬查命中区
                if self._absorb and now - self._btn_at > 0.3:
                    log("吸附收（松手后）")
                    self._absorb = False
                continue
            if self._press_at is not None:      # 在拖小人自己，别叠一层盘
                continue
            win = self._win
            rows = self._sil_rows
            if win is None or rows is None:
                continue
            pos = cursor_pos()
            local = (pos[0] - win.x, pos[1] - win.y)
            if self._down_at is None:
                self._down_at = local
                continue
            moved = math.hypot(local[0] - self._down_at[0],
                               local[1] - self._down_at[1]) > ABSORB_MOVE_PX
            near = _dist_to_rows(rows, local[0], local[1]) <= ABSORB_PX
            if near:
                self._near_at = now
            if moved and near:
                if not self._absorb:
                    log(f"吸附开 光标({local[0]},{local[1]}) 距轮廓 "
                        f"{_dist_to_rows(rows, local[0], local[1]):.0f}px")
                self._absorb = True
            elif now - self._near_at > ABSORB_LINGER_S:
                if self._absorb:
                    log("吸附收")
                self._absorb = False

    # ---------- 交互 ----------

    def _on_click(self, x: int, y: int) -> None:
        # 话筒已经搬到底下那条上了，小人身上只剩"拖着走"这一件事
        # 记住光标相对窗口的偏移。用屏幕坐标算，客户区坐标在窗口移动时会跳。
        mx, my = cursor_pos()
        assert self._win is not None
        self._press_at = (mx - self._win.x, my - self._win.y)

    def _on_move(self, _x: int, _y: int) -> None:
        if self._press_at is None or self._pressing:
            return
        mx, my = cursor_pos()
        assert self._win is not None
        x, y = clamp_to_screen(
            mx - self._press_at[0], my - self._press_at[1],
            self._win.width, self._win.height, body=self._body_box(),
        )
        self._win.move(x, y)
        self._drag_moved = True
        if self._bar is not None:
            # 条不等下一帧：拖人的时候条晚 60ms 跟上，看起来就是"掉了一截"
            self._bar.follow(self._win.x, self._win.y, self._win.width, self._win.height)

    def _on_release(self, _x: int, _y: int) -> None:
        if self._pressing:
            self._pressing = False
            self._release()
            return
        moved = self._drag_moved
        self._press_at = None
        self._drag_moved = False
        if moved:
            self._save_position()

    def _on_capture_lost(self) -> None:
        """鼠标被别的窗口抢走（弹菜单、系统弹窗、切走）：松手那一刻再也收不到。

        不在这里收麦的话，界面会一直停在“正在听…”，下一句还会被顶掉。
        正常松手时先走 `_on_release` 再放捕获，那时 `_pressing` 已经是 False，这里不会重复收。
        """
        self._press_at = None
        self._drag_moved = False
        if self._pressing:
            self._pressing = False
            self._let_go_of_mic()

    def _let_go_of_mic(self) -> None:
        """把按着的那段录音丢掉（不发问），麦克风立刻放开。"""
        if self._voice is not None:
            self._voice.cancel()

    def _on_wheel(self, delta: int) -> None:
        step = 0.1 if delta > 0 else -0.1
        value = round(min(MAX_SCALE, max(MIN_SCALE, self._scale + step)) * 10) / 10
        if abs(value - self._scale) < 1e-6:
            return
        self._scale = value
        # 只重排缓冲内的坐标，窗口尺寸和位置都不动 —— 这才是缩放不闪的原因
        self._lay = self._scene.place(value)
        self._last_key = None      # 强制下一帧重绘

    def _poll_hotkey(self, now: float) -> None:
        """按住说话。每帧问一句"那个键还按着吗"，搭现成的 60ms 帧循环。

        不能用 RegisterHotKey：它像门铃，只告诉你有人按了，不告诉你什么时候松手。
        而"按住说话"的松手时刻就是发问时刻。
        """
        spec = self._settings.hotkey_spec
        if spec is None or self._dialog is not None or self._menu is not None:
            # 设置窗、菜单、勾书弹窗开着时不抢键——老师可能正想在里面按 Ctrl+A 全选 Key
            # 但这根麦不能一直提着：菜单一开就补一次松手，否则松手那一刻永远收不到，
            # 界面卡在"正在听…"，下一句话还会被顶掉。
            if self._hot_down:
                self._hot_down = False
                self._release()
            return
        vk, mods = spec
        down = key_down(vk) and mods_down(mods) and now >= self._hot_from
        if self._ask_box is not None and self._ask_box.alive:
            # 打字框开着时，只有"按住说话"这个键能把它顶掉：老师按麦就是想说话，
            # 让框一直占着键等于让麦克风失灵。别的键照旧留给输入框。
            if not down:
                self._hot_down = False
                return
            self._ask_box.dismiss()
            self._ask_box = None
        if down == self._hot_down:
            return
        self._hot_down = down
        if down:
            self._press()
        else:
            self._release()

    def _on_menu(self) -> None:
        """右键弹菜单。

        原来右键就是退出：课堂上手一滑，桌宠当场消失，而且没有任何办法叫回来
        （只能重新去找启动脚本）。不可逆的动作必须多点一步。
        """
        if self._win is None:
            return
        # 按着麦时弹出菜单：菜单会盖住按钮，松手收不到，麦就一直开着。
        # 先把这段录音丢掉，菜单里点什么都干净。
        if self._pressing:
            self._pressing = False
            self._let_go_of_mic()
        if self._prep_panel is not None:
            self._prep_panel.close()
            self._prep_panel = None
        if self._menu is not None:
            self._menu.close()
        self._menu = PopupMenu(
            self._menu_items(self._other_deck()), self._dpi
        )
        self._menu.show_at()

    @staticmethod
    def _menu_items(other: str | None = None) -> tuple:
        """右键菜单：只剩程序级的几件事。

        课堂动作都有更顺手的入口——课件拖到小人身上、资料用哪几份看语音条上方
        那一行标签、提问和命令走脚下的输入条。右键里再放一份，
        老师就得猜哪个才算数。

        **状态音不在这里**：设置页「数字人」那页早就有这一项。两个入口改同一个
        开关，迟早出现"右键说开、设置里关着"的分裂。归设置一处，改完当场生效。

        **班级不在这里**（OPT-2026-11-05 砍）：本班记忆会把这个班的事灌进另一个
        班的每一轮上下文，撤掉整个班级壳之后它几乎什么都不剩。

        `other` 是双开时还开着的另一份课件：给了就在最上面加一行「改用」。

        2026-11-02：**「备课…」撤掉**——拖入自动备课，备课框由拖入和标签「+N」
        打开；清单管理（逐份移出、看全单）走标签和备课框，不再占右键一格。
        """
        rows: list[tuple[str | None, str]] = []
        if other:
            # 双开两份时，老师心里那份未必是"活跃窗口"那份：给一手动的入口
            rows.append((f"改用《{os.path.basename(other)}》", f"deck:{other}"))
            rows.append((None, ""))
        rows.extend(
            [
                ("设置…", "settings"),
                ("关于", "about"),
                ("检查更新…", "update"),
                (None, ""),
                ("退出", "quit"),
            ]
        )
        return tuple(rows)

    def _on_wake(self) -> None:
        """另一个实例双击了 exe：给个反馈，别让人以为程序没反应。"""
        self._show_notice("已经开着一只了")

    def _save_position(self) -> None:
        if self._win is not None:
            save_window_position(self._win.x, self._win.y)

    def _act(self, action: str | None) -> None:
        """菜单选了之后。action 为 None 表示点了外面，什么都不做。"""
        if self._win is None or not action:
            return
        if action == "quit":
            # DestroyWindow 只能在建窗口的那个线程里调，所以不在这里关，
            # 留下时间戳让下一帧去关——中间这 0.7 秒正好让"收工"看得见。
            self._quit_at = time.monotonic() + BYE_HOLD_S
            self._flash("bye", "happy", hold=BYE_HOLD_S + 0.3)
            self._beep("bye")
            self._last_key = None
        elif action == "about":
            message_box(self._win.hwnd, self._about_text(), TITLE)
        elif action == "update":
            self._start_update_check()
        elif action == "settings":
            self._open_settings()
        elif action.startswith("deck:"):
            self._switch_deck(action.split(":", 1)[1])

    # ---------- 自动更新 ----------

    def _start_update_check(self) -> None:
        """右键「检查更新…」：先看有没有新版，有就问过老师再下载（网络放后台线程）。"""
        if getattr(self, "_updating", False):
            self._show_notice("正在更新，稍等", limit=30)
            return
        if not getattr(sys, "frozen", False):
            message_box(
                self._win.hwnd if self._win is not None else 0,
                "当前是源码运行，自动更新只对成品 exe 生效。",
                TITLE,
            )
            return
        self._updating = True
        self._show_notice("正在检查更新…", limit=30)
        threading.Thread(
            target=self._update_check_worker, name="pet-update", daemon=True
        ).start()

    def _update_check_worker(self) -> None:
        from . import update as update_module

        try:
            info = update_module.check_update()
        except update_module.UpdateError as exc:
            log(f"检查更新失败：{exc}")
            self._queue.put(("update", ("error", str(exc) or "检查更新失败")))
            return
        except Exception as exc:
            log(f"检查更新出错 {type(exc).__name__}: {exc}")
            self._queue.put(("update", ("error", "检查更新失败")))
            return
        payload = ("available", info) if info is not None else ("uptodate", None)
        self._queue.put(("update", payload))

    def _update_download_worker(self, info: Any) -> None:
        from . import update as update_module

        try:
            workdir = update_module.new_workdir(info.version)
            last = {"pct": -1}

            def progress(done: int, total: int) -> None:
                if total <= 0:
                    return
                pct = min(100, int(done * 100 / total))
                if pct >= last["pct"] + 5 or pct == 100:
                    last["pct"] = pct
                    self._queue.put(("update", ("progress", pct)))

            zip_path = update_module.download_update(
                info, workdir / "update.zip", progress=progress
            )
            extracted = update_module.extract_update(zip_path, workdir / "app")
            exe = Path(sys.executable).resolve()
            update_module.launch_updater(
                extracted, parent_pid=os.getpid(), exe_path=exe, work_dir=workdir
            )
        except update_module.UpdateError as exc:
            log(f"更新失败：{exc}")
            self._queue.put(("update", ("error", str(exc) or "更新失败")))
            return
        except Exception as exc:
            log(f"更新出错 {type(exc).__name__}: {exc}")
            self._queue.put(("update", ("error", "更新失败，看日志")))
            return
        self._queue.put(("update", ("restart", None)))

    def _on_update_event(self, event: tuple) -> None:
        """更新状态全在主线程处理：弹框、提示、排退出都只在这里做。"""
        stage = event[0]
        hwnd = self._win.hwnd if self._win is not None else 0
        if stage == "uptodate":
            self._updating = False
            message_box(hwnd, f"已经是最新版本（v{__version__}）。", TITLE)
        elif stage == "error":
            self._updating = False
            message_box(hwnd, f"更新没成功：{event[1]}", TITLE, warn=True)
        elif stage == "available":
            info = event[1]
            ok = message_box(
                hwnd,
                f"发现新版本 v{info.version}\n当前版本 v{__version__}\n\n"
                "现在下载并更新吗？更新完成后会自动重启。",
                TITLE,
                confirm=True,
            )
            if not ok:
                self._updating = False
                self._show_notice("已取消更新", limit=30)
                return
            self._show_notice("正在下载更新 0%", limit=40)
            threading.Thread(
                target=self._update_download_worker,
                args=(info,),
                name="pet-update",
                daemon=True,
            ).start()
        elif stage == "progress":
            self._show_notice(f"正在下载更新 {int(event[1])}%", limit=40)
        elif stage == "restart":
            self._show_notice("正在安装更新，马上重启…", limit=40)
            self._quit_at = time.monotonic() + 0.8

    def _switch_deck(self, path: str) -> None:
        """右键「改用《x》」/ 点标签：老师亲手定的，最后一次动作说了算。

        这个指针只活这一摊：老师换文件/换放映，它就自动失效（`session` 管这事）。
        """
        if self._sess().locked:
            # 放映锁：屏幕那份是页码锚点，右键也不能把它换掉
            self._show_notice("放映中，当前跟着屏幕走", limit=40)
            return
        deck = self._current_deck()
        if deck and _same_path(path, deck):
            self._show_notice("它就是当前这份", limit=30)
            return
        self._sess().pin(path)
        self._show_notice(f"当前改成《{os.path.basename(path)}》", limit=30)
        log(f"改用当前 {path}")
        self._load_current(path)

    # ---------- 语音条上方那一行文件标签 ----------

    def _refresh_tags(self) -> None:
        """把桌上的清单交给标签条。拖入、备课、删掉之后都叫它刷一次。

        标签条不留第二份账：每次都现问 `session`——它就是备课框里那张单子的
        缩略视图，两个视图、一份来源。
        """
        bar = getattr(self, "_bar", None)
        if bar is None:
            return
        bar.set_tags(tags.row(self._sess().materials, self._current_deck()))
        bar.tick(time.monotonic())

    def _prep_folder(self) -> str:
        """备课从哪个文件夹读起：有当前用它所在的文件夹，没有用桌上第一份的。"""
        session = self._sess()
        base = session.path or (session.materials[0] if session.materials else "")
        return os.path.dirname(str(base)) if base else ""

    def _tag_clicked(self, path: str) -> None:
        """点标签＝把这一份设为当前。这是"多份文件换着用"最快的路。

        放映中不动屏幕那份：页码锚点必须和屏幕一致，什么时候换是老师按放映器定的。
        """
        if self._sess().locked:
            self._show_notice("放映中，当前跟着屏幕走", limit=40)
            return
        deck = self._current_deck()
        if deck and _same_path(path, deck):
            self._show_notice("它就是当前这份", limit=30)
            return
        self._switch_deck(path)
        self._refresh_tags()

    def _tag_removed(self, path: str) -> None:
        """点错号：把这一份从桌上移出去，当场重备——老师删它就是为了让它别再说错话。

        删的要是当前那份，就真的清掉它的身份，绝不一边说"已移除"一边还读它。
        正在说话就先记下，等这一轮答完再重算（不掐断半句话）。
        """
        session = self._sess()
        deck = self._current_deck()
        removing_deck = bool(deck and _same_path(path, deck))
        locked = session.locked
        if locked and _same_path(path, locked):
            # 屏幕那份是页码锚点：放映中不能从这一摊移除，停了再说
            self._show_notice(
                "放映中，屏幕这份还得当页码锚点；停了放映再移除", limit=40
            )
            return
        if not session.remove_material(path):
            return                       # 桌上本来没它：别白重备一遍
        # 框开着就跟着重画：清单只有一份，两个视图不许各说各话
        panel = getattr(self, "_prep_panel", None)
        if panel is not None and panel.alive:
            panel.drop(path)
        if removing_deck:
            # 会话里也清干净：编辑窗口还开着它，也不能再冒充当前
            session.drop_deck(deck)
        self._refresh_tags()
        name = os.path.splitext(os.path.basename(path))[0]
        self._show_notice(f"已移除《{name}》，要加回来再拖一次", limit=48)
        log(f"标签移除 {path}")
        keep = list(session.materials)
        current = session.path
        if not keep:
            # 一份不剩：不管刚删的是不是当前那份，都得当场闭嘴。
            # 判据只看桌上还剩什么（D32/D35），不看删掉了哪一份。
            # 正在读的那一轮读的还是删之前的清单：它的结果回来时也不许挂。
            self._prep_stale = True
            # 说话时记下的旧重备、还没跑的备课，一起作废：不能答完又把删掉的备回来（B2）
            self._reprep_wait = None
            self._prep_waiting = None
            if self._voice is not None:
                detach = getattr(self._voice, "detach_lesson", None)
                if detach is not None:
                    detach()
            # 旧挂载可能还记着刚删的那份；先清干净，不能让它保持 ready 放行提问
            session.clear_loaded()
            # 窗口里/手里还有一份不在桌上的课件（外部打开的）：它没被删，
            # 按剩下这一份重新读起来，不能卸空了还装作就绪（B8/B13）
            if current:
                self._load_current(current)
            return
        # 还留着别的资料：旧挂载/旧笔记里可能还有刚删的那份，当场失效；
        # 新备课回来之前门先关着，绝不放行答旧内容（B1/B4）
        if self._voice is not None:
            detach = getattr(self._voice, "detach_lesson", None)
            if detach is not None:
                detach()
        # 旧内容连同 ready 状态一起作废；否则 begin_loading 走同路径捷径时
        # 会继续把旧挂载当就绪，备课完成到新挂载之间的窗口就会放行通用问答
        session.clear_loaded()
        if current:
            session.begin_loading(current)
        job = self._reprep_job(keep, "" if removing_deck else deck)
        if self._state == "speaking":
            self._reprep_wait = job
            return
        self._reprepare(job)

    def _reprep_job(self, files: list, main: str | None = None) -> tuple[str, list[str]]:
        """重备要交给语音的那两样：读哪一份、只读哪几份。

        `main` 为空表示这一摊不要课本：不再把刚删掉的那份悄悄插回去。
        """
        keeps = [str(item) for item in files]
        if main and not any(_same_path(main, item) for item in keeps):
            # 课本本身可能不在清单里（老师直接放的那份）：备课要读它，得带上
            keeps.insert(0, main)
        return (main or "", keeps)

    def _reprepare(self, job: tuple[str, list[str]]) -> None:
        if self._voice is None:
            return
        main, files = job
        if main:
            target = main
        else:
            # 没有课本：从剩下第一份文件所在的文件夹读起（`no_deck` 别再挑一份出来）
            target = os.path.dirname(str(files[0])) if files else ""
        if not target:
            return
        if getattr(self._voice, "preparing", False):
            # 手头这轮还没读完：这时删的那份，等它读完由 `_prep_round_is_stale` 对出来、
            # 按现况重备。这里不记账也不插队（voice 忙着，接了也是扔掉）
            return
        self._show_notice("我重新看一下资料", limit=30)
        # 这一轮也是「开读」：桌面快照跟着换，备完才不会拿旧清单对出「少了一份」
        self._prep_files = list(files)
        self._prep_desk = tuple(self._sess().materials)
        panel = self._prep_panel
        if panel is not None and panel.alive:
            panel.begin_again()
        if main:
            self._voice.prepare(target, files=files)
        else:
            self._voice.prepare(target, files=files, no_deck=True)

    # ---------- 命令 ----------

    def _run_command(self, name: str) -> None:
        """命令落地。判定在 `commands` 里做，这里只管"照做"。

        每条命令都要给一个看得见或听得见的回应——说了没反应，老师会以为没生效，
        然后再说一遍；同一件事做两次比做错更麻烦。
        """
        if name == "forget":
            self._forget_deck()
        elif name == "quit":
            self._arm_quit()
        elif name == commands.TYPED_ONLY:
            self._show_notice("这条只能在输入框里打：/重来、/退出", limit=30)
        else:
            self._show_notice(commands.hint(), limit=30)

    def _say(self, text: str) -> None:
        """说一句不经过模型的话，同时把这句话显示在卡片上。"""
        self._show_notice(text)
        if self._voice is not None:
            self._voice.speak(text)

    def _forget_deck(self) -> None:
        """重来：把当前这份忘干净、重新认识一遍；桌上的清单一个字不动（D-3）。

        只清"学到的"（当前、页码、这份的笔记），**不否认屏幕上放着的那份**——
        PPT 还在放就是事实。清完立刻原地把它重新读一遍（这时它是一份"没备过"的
        文件）；PPT 没开（备课中途投错了）就彻底空，条上退回"还没加文件"。
        """
        deck = self._current_deck()
        self._sess().forget_current()       # 这一份散掉（笔记跟着），桌面清单不动
        opened = self._file
        if self._voice is not None and not opened:
            self._voice.detach_lesson()       # 没有屏幕文件：卸课件、退回通用问答
        if opened:
            # 走 `watch` 而不是直接改 `session`：课本是谁只有 session 说了算。
            # `forget_current()` 刚把当前清空，这里按窗口事实重新认领一次。
            self._sess().watch(opened, self._showing)
            if self._voice is not None:
                # 先让版本键失效，再走同一条挂载；旧问答留到新对象建好再换
                self._voice.invalidate_loaded()
            self._load_current(opened)
            self._say("这份文件忘了，我重新读一遍")
        else:
            self._say("已经忘了这份文件，重新拖给我")
        log(f"重来：{deck or '没有文件'}，忘了这份的笔记和页码")

    def _arm_quit(self) -> None:
        """`/退出` 要连输两次：手滑一次不该把助教关掉。

        真关走的还是右键菜单那条路（`_act("quit")`），不另写一套关闭逻辑。
        """
        now = time.monotonic()
        if now < getattr(self, "_quit_armed", 0.0):
            self._quit_armed = 0.0
            self._act("quit")
            return
        self._quit_armed = now + QUIT_ARM_S
        self._show_notice("再输一次 /退出 就关掉", limit=24)

    def _open_prep_panel(self):
        """备课框：没开着就开一个，已经开着就接着用同一个。

        语音没起来也照开：收文件、记清单不归语音管，别让老师白拖一趟。
        """
        from .prep_ui import PrepPanel

        panel = self._prep_panel
        if panel is not None and panel.alive:
            return panel
        # 清单只在 `session` 里活一份，开框就是它的视图：不会出现"空框以为资料丢了"
        panel = PrepPanel(
            self._dpi, session=self._sess(), folder=self._prep_folder(),
            prepared=self._sess().prepared, on_remove=self._tag_removed,
        )
        panel.show_at()
        self._prep_panel = panel
        return panel

    def _sync_prep_panel(self) -> None:
        """放映状态变了就让备课框重画：当前来自 session，框里不再存副本。"""
        panel = getattr(self, "_prep_panel", None)
        if panel is not None and panel.alive:
            panel.refresh()

    def _on_drag_state(self, hot: bool) -> None:
        """有文件悬在小人上方：换表情＋脚边提示，和吸附盘同一副样子。

        OLE 回调里只改标记，画由下一帧做。
        """
        if hot != self._drop_hot:
            self._drop_hot = hot
            self._last_key = None

    def _sess(self) -> Session:
        """这节课的账。半构造的测试对象第一次问就现建一个，别炸在空上。"""
        if self._session is None:
            self._session = Session()
        return self._session

    def _voice_gate(self) -> str | None:
        """问答门只问 `Session`：有当前没内容就明说，不许退回通用问答装读过。"""
        return self._sess().ask_gate()

    def _voice_current(self) -> str | None:
        """`PetVoice` 拼提示词时要的"当前文件"：只从 `Session` 取。"""
        return self._current_deck()

    def _in_voice_pool(self, path: str) -> bool:
        """目标是不是已经挂在手里的这份池子里。"""
        voice = self._voice
        lesson = getattr(voice, "lesson", None) if voice is not None else None
        if lesson is None:
            return False
        return any(
            _same_path(str(item.get("path") or ""), path)
            for item in lesson.sources
        )

    def _note_version_current(self, path: str) -> bool:
        """手里挂着的这份，是不是按桌上最新那份笔记读出来的。

        同池换当前只换指针、不重读整池的前提是资料没变；可拖进/删掉资料会重新
        备课，新笔记的 created 变新，上下文必须跟着换新。只看"在池子里"会把
        重备的结果挡在门外，回答一直停在旧那一摊（2026-12-22 拖入 B 问 B 总答 A）。
        """
        sess = self._sess()
        loaded = sess.loaded_version
        if not loaded:
            return False
        note = sess.note_for(path)
        if note is None:
            # 桌上没有对应的笔记：维持旧口径，同池换当前只换指针
            return True
        return abs(float(loaded[2]) - float(note.created)) < 1e-6

    def _load_current(self, path: str | None) -> None:
        """四个入口共用的装载路：先写状态，再交给语音后台读。

        同一池里的非跟页文件只换指针，不重读整池——前提是资料没变（已经按最新
        笔记读过）；重新备过课就必须重挂。同一份文件已经在读或者已经读好，
        就直接复用那一次——拖入和"打开文件"是两个入口，但同一份文件只该有
        一次装载。同池换另一份跟页文件只换页锚点，旧内容顶到新内容建好，不出现空档。
        """
        path = path or None
        if not path:
            return
        voice = self._voice
        if voice is None:
            self._pending_file = path
            return
        # 手里挂的内容可能还夹着已经关掉的外部课件/刚被清掉的旧笔记来源：
        # 这种旧挂载必须立刻卸掉重挂，不能靠“同池换当前”把外部文件继续带进回答（I3）。
        old_lesson = getattr(voice, "lesson", None)
        sess = self._sess()
        if old_lesson is not None and self._lesson_matches_desk(old_lesson):
            detach = getattr(voice, "detach_lesson", None)
            if detach is not None:
                detach()
                # 越界旧挂载已作废：会话里的 ready 也不能继续顶着，重挂期间门要关着
                sess.clear_loaded()
        if voice.reuses(path):
            log(f"这份已经在手里，不重复装载 {os.path.basename(path)}")
            return
        in_pool = self._in_voice_pool(path)
        if (
            sess.status == "ready"
            and Path(path).suffix.lower() not in (".pptx", ".pdf")
            and in_pool
            and self._note_version_current(path)
        ):
            return
        sess.begin_loading(path, keep_old=in_pool)
        voice.attach_lesson_file(path)

    def _deck(self) -> tuple[str | None, str]:
        """当前是哪份、凭什么——答案只从 `session` 取，这里不自己记。

        **只读**：窗口事实由 `_handle` 里那两处 `watch` 报进去。以前这里顺手
        报事实，等于画一次卡片就可能把课给换了——读的地方不许改状态。
        """
        session = self._sess()
        return session.path, session.source

    def _current_deck(self) -> str | None:
        """当前是哪份：最后一次动作定的那份（打开/点标签/放映）。"""
        return self._deck()[0]

    def _other_deck(self) -> str | None:
        """还开着、但不是当前的那另一份文件（双开时给卡片/右键用）。"""
        from .prep import same_file

        deck = self._current_deck()
        for path in self._open_now:
            if Path(path).suffix.lower() not in (".pptx", ".pdf"):
                continue
            if deck and same_file(path, deck):
                continue
            return path
        return None

    def _on_files(self, paths: list[str]) -> None:
        """松手拿到路径。这里是 OLE 的 Drop 回调，别当场开窗口，先排队。"""
        self._queue.put(("dropped", tuple(paths)))

    def _intake(self, paths: list[str]) -> None:
        """往小人身上投进来的一批：收下、说清楚，清单交给备课框。

        扫文件夹、探文件头都慢（3400 个文件近 1 秒，U 盘成倍）：挪到后台线程，
        界面线程只负责马上应一声。扫完的结果以 `intaked` 事件回到这里接着办。
        """
        if not paths:
            return
        log(f"投课件 {len(paths)} 项：{'、'.join(os.path.basename(p) for p in paths)}")
        now = time.monotonic()
        self._bounce_until = now + BOUNCE_S
        self._face = first_face(self._available(), "take") or "happy"
        self._face_until = now + FACE_HOLD_S
        self._last_key = None
        # 先给一句不打包票的「收到了」：扫完才知道有没有能用的，准话留到扫完再说。
        # 早先这里直接说「✓ 收下了」，拖个 .txt 进来就成了先骗人再改口（审核 P2-4）。
        self._show_notice("收到，正在看…")
        self._beep("take", quiet=getattr(self, "_state", "idle") == "speaking")
        self._intake_seq += 1
        deck = self._current_deck()
        threading.Thread(
            target=self._intake_worker, args=(self._intake_seq, tuple(paths), deck),
            name="pet-intake", daemon=True,
        ).start()

    def _intake_worker(self, seq: int, paths: tuple[str, ...], deck: str | None) -> None:
        from . import intake

        try:
            verdict = intake.decide(list(paths), deck)
        except Exception as exc:            # 扫描是这一线程唯一的活：出错只记一笔
            log(f"扫拖入的文件出错 {type(exc).__name__}: {exc}")
            self._queue.put(("intaked", (seq, None)))
            return
        self._queue.put(("intaked", (seq, verdict)))

    def _apply_intake(self, payload: Any) -> None:
        """后台扫完了：按**拖入顺序**落地（在界面线程里跑）。

        两批拖入各起一个扫描线程，谁先扫完谁先回来；落地顺序必须还是拖入顺序，
        否则「第一批的第一份成为当前」会取到后一批的（审核 P2-4）。
        """
        seq, verdict = payload
        self._intake_held[seq] = verdict
        while self._intake_done + 1 in self._intake_held:
            self._intake_done += 1
            self._land_intake(self._intake_held.pop(self._intake_done))

    def _land_intake(self, verdict: Any) -> None:
        """一批扫完的结果落地：按扫描结果定当前、开备课框。"""
        if verdict is None:
            self._show_notice("这批文件没能读出来，换个方式再试", limit=40)
            return
        deck = self._current_deck()
        if not verdict.files:
            self._show_notice(verdict.rejects[0] if verdict.rejects else "这个我用不了", limit=40)
            return
        sess = self._sess()
        # 先认清哪几份是新收的：重复拖同一份不能先喊「✓ 收下了」再改口（B12）
        seen = list(sess.materials)
        fresh_count = 0
        for item in verdict.files:
            if not any(_same_path(item, old) for old in seen):
                fresh_count += 1
                seen.append(item)
        if verdict.rejects:
            self._show_notice(verdict.rejects[0], limit=40)
        elif verdict.notes:
            # 当场交代：这份太大/像扫描版，当资料用。老师不用点开框才明白。
            self._show_notice(verdict.notes[0], limit=52)
        elif fresh_count:
            # 扫完了、确实都收下了：这一句才是准话
            self._show_notice("✓ 收下了")
        else:
            self._show_notice("这几份已经在清单里了，没有重复加", limit=40)
        # 扁平规则：没有当前、也没有打开的文件时，第一批的第一份成为当前。
        # 已经有当前（或窗口里开着文件）就只加资料，不改当前。
        if (
            verdict.main
            and not self._showing
            and not self._sess().window_file
            and not deck
        ):
            self._sess().pin(verdict.main)
            log(f"当前设为 {verdict.main}")
            self._load_current(verdict.main)
        panel = self._open_prep_panel()
        if panel is None:
            return
        if not fresh_count:
            note = None
        elif verdict.main and not deck:
            note = f"当前：《{os.path.basename(verdict.main)}》"
        else:
            note = f"收下 {fresh_count} 份 · 这就开始读"
        # 这一批已经在 `_intake_worker` 里扫过了：交下去的是收下的文件清单，
        # 框里不用再翻目录、再探 PDF 头（审查问题 20）。
        panel.add(list(verdict.files), note=note, already_scanned=True)
        # 上一轮还在读：新框先别自动开读（两秒后撞上在跑那轮，voice 会把活儿扔掉）。
        # 改成"排着"，等这一轮读完由桌宠接着排它。
        if getattr(self._voice, "preparing", False) and getattr(
            panel, "waiting_for_turn", False
        ):
            panel.hold("手头这批读完就接着读，不用再动")
        # 拖进来当场就进清单（`session`），标签条立刻有内容：框里两秒后自己开读
        self._refresh_tags()

    def _apply_prep(self, job: Any) -> None:
        """框里交回来的：要不要重跑、跑哪几份、当前是谁。"""
        from .prep import same_file
        from .prep_ui import Job

        if job.mode == "focus":
            # 只换当前，不重读：资料集没变，高亮跟过去就行
            sess = self._sess()
            if job.main and sess.materials and not (
                any(same_file(job.main, item) for item in sess.materials)
                or (sess.window_file and same_file(job.main, sess.window_file))
            ):
                # 排着队时那一行已经被删了：作废，别把一个不在桌上的文件设成当前
                self._refresh_tags()
                return
            if job.main:
                sess.pin(job.main)
                self._load_current(job.main)
            self._refresh_tags()
            panel = self._prep_panel
            if panel is not None and panel.alive:
                panel.say(f"当前：《{os.path.basename(job.main)}》")
            return
        if not job.files:
            self._show_notice("清单里没有能读的资料")
            return
        if job.mode != "prep":
            # 清单没变（没有任何新资料要读）：只把清单记下，不重读整份课件
            added = sum(1 for item in job.files if not same_file(item, job.main))
            panel = self._prep_panel
            if panel is not None and panel.alive:
                panel.say(f"资料已加 {added} 份")
            else:
                self._show_notice(f"资料已加 {added} 份")
            self._refresh_tags()
            return
        # 框里排下这一轮之后，桌上可能又被删/加过：开读前按此刻清单对一遍，
        # 不能拿含已删文件的旧名单去备（否则备出的笔记夹带已删文件，又得作废）
        sess = self._sess()
        desk = list(sess.materials)
        if desk:
            allowed = list(desk)
            current = sess.path
            main = job.main or ""
            relevant = any(same_file(main, item) for item in allowed) or bool(
                main and current and same_file(main, current)
            )
            if not relevant:
                main = current or ""
            if main and not any(same_file(main, item) for item in allowed):
                allowed.insert(0, main)
            job = Job("prep", job.folder, tuple(allowed), main)
        elif getattr(self, "_prep_stale", False):
            # 桌上已经删光，排着队的旧名单作废
            panel = self._prep_panel
            if panel is not None and panel.alive:
                panel.finish(False, "桌上的资料已经清空了", cancelled=True)
            return
        if self._voice is None:
            # 语音没起来，备课这活儿它干不了：记下来，等语音就绪自动接着跑。
            # 清单已经在 `session` 里（拖进来那一刻就记上了），文件不会丢。
            self._prep_waiting = job
            panel = self._prep_panel
            if panel is not None and panel.alive:
                panel.finish(False, "语音还在准备，好了会自动接着备，不用再点")
            else:
                self._show_notice("语音还在准备，好了会自动接着备")
            return
        self._prep_waiting = None
        panel = self._prep_panel
        if getattr(self._voice, "preparing", False):
            # 上一轮还没读完：这批先记着，不插队（插进去 voice 会把活儿扔掉）。
            # 等上一轮的结果回来，`_reprep_desk_grown` 拿清单对 _prep_files 接着排它。
            log(f"备课还在跑，先排着（{len(job.files)} 份）")
            if panel is not None and panel.alive:
                panel.hold("手头这批读完就接着读，不用再动")
            else:
                self._show_notice("手头这批读完就接着读")
            return
        if panel is not None and panel.alive:
            panel.begin_again()          # 语音迟到补跑的这轮，框从失败态拉回「正在备课」
        # 没有课本时拿这一课的文件夹当读的起点：文件是根目录里的散文件，就退回第一份
        target = job.main or job.folder or (job.files[0] if job.files else "")
        log(f"开始备课（清单 {len(job.files)} 份） {target}")
        self._prep_files = list(job.files)
        # 开读那一刻的桌面：备完拿它对「少了谁」（读的期间被点 × 删掉的要重备）。
        # 这里不清 _prep_stale——它要活到「重备那一轮的结果回来」才清
        self._prep_desk = tuple(self._sess().materials)
        panel = self._prep_panel
        if panel is not None and panel.alive:
            panel.begin_again()
        self._voice.prepare(target, files=list(job.files), no_deck=not job.main)

    def _reprep_desk_grown(self) -> None:
        """这一轮读完，清单里还有它没读的：接着排一轮，别让承诺落空（D1）。

        两种来路：① 框关着时又拖进来几份；② 上一轮还在读、新框被 `hold()` 挡住。
        框自己排了下一轮（`finish()` 的 `_pending`）时这里不插手，免得排两轮。
        """
        prep_files = getattr(self, "_prep_files", None)
        if prep_files is None:
            return
        from .prep import same_file

        extra = [
            item for item in self._sess().materials
            if not any(same_file(item, seed) for seed in prep_files)
        ]
        if not extra:
            return
        from .prep_ui import Job

        files = list(self._sess().materials)
        main = self._sess().path or ""
        if main and not any(same_file(item, main) for item in files):
            files.insert(0, main)          # 当前不在清单里：备课得一起读它
        folder = os.path.dirname(main) if main else (os.path.dirname(files[0]) if files else "")
        log(f"备课期间又收下 {len(extra)} 份（框已关）：接着读")
        self._apply_prep(Job("prep", folder, tuple(files), main))

    def _prep_round_is_stale(self) -> bool:
        """这一轮读的还是删之前的清单吗：开读时的桌面快照里，有文件现在不在桌上了。"""
        snapshot = getattr(self, "_prep_desk", None)
        if not snapshot:
            return False
        from .prep import same_file

        desk = self._sess().materials
        return any(not any(same_file(seed, item) for item in desk) for seed in snapshot)

    def _desk_has_new_files(self) -> bool:
        """桌上有没有这一轮还没读到的文件（开读后又拖进来的）。"""
        from .prep import same_file

        desk = self._sess().materials
        if not desk:
            return False
        prep_files = getattr(self, "_prep_files", None)
        if not prep_files:
            return True
        return any(
            not any(same_file(item, seed) for seed in prep_files) for item in desk
        )

    def _lesson_matches_desk(self, lesson: Any) -> str:
        """挂进来的内容有没有夹带桌上/当前之外的文件；返回第一个越界路径，空串＝没问题。"""
        sess = self._sess()
        allowed = list(sess.materials)
        if sess.path:
            allowed.append(sess.path)
        if sess.window_file:
            allowed.append(sess.window_file)
        for item in getattr(lesson, "sources", None) or []:
            raw = str(item.get("path") or "")
            if raw and not any(_same_path(raw, good) for good in allowed):
                return raw
        return ""

    def _reprep_from_desk(self) -> None:
        """按桌上现况重备一轮（读的期间有文件被删）。"""
        from .prep import same_file
        from .prep_ui import Job

        files = list(self._sess().materials)
        if not files:
            return
        main = self._sess().path or ""
        if main and not any(same_file(item, main) for item in files):
            files.insert(0, main)          # 当前不在清单里：备课得一起读它
        folder = os.path.dirname(main) if main else (os.path.dirname(files[0]) if files else "")
        log("备课期间有文件被删：按桌上现况重备")
        self._prep_stale = True            # 重备开始：这一摊的结果挂之前先别认
        self._apply_prep(Job("prep", folder, tuple(files), main))

    def _open_ask_box(self, hint: str = "") -> None:
        """打字提问的备用卡片：识别没听清时自动弹出来，用完就收。

        平时打字走脚下横条拉开的输入框（`bar.py`）；这张卡片只在"没听清"这种
        临时场合出现。它也会短暂拿走焦点——打字必须有焦点，关掉时自己把焦点
        还给打开前的窗口，老师不用再点一下 PowerPoint。
        """
        if self._win is None:
            return
        if self._voice is None:
            self._show_notice("语音还在准备，稍等一下")
            return
        if self._ask_box is not None and self._ask_box.alive:
            self._ask_box.focus()
            return
        from .ask_ui import AskBox

        try:
            box = AskBox(self._win.hwnd, self._submit_typed, self._dpi, hint)
            box.show_near(self._win.x, self._win.y, self._win.width, self._win.height)
        except OSError as exc:
            log(f"打字窗打不开 {type(exc).__name__}: {exc}")
            self._show_notice("输入框打不开，看日志")
            return
        self._ask_box = box

    def _page_for_answer(self) -> int | None:
        """问答用的页码：一律换成课件的张号。

        放映时报的是“第几张可见页”，隐藏页不参与，和课件张号对不上
        （第 3 张藏起来了，放映第 3 页其实是第 4 张）；编辑状态报的就是张号，
        停在隐藏页上也照样能答——老师备课本来就会翻隐藏页。
        """
        if self._page is None:
            return None
        lesson = self._voice.lesson if self._voice is not None else None
        if lesson is None:
            return self._page
        return (
            lesson.page_for_show(self._page)
            if self._showing
            else lesson.page_for_edit(self._page)
        )

    def _submit_typed(self, text: str) -> bool:
        """抽屉底部的打字行按了回车：这句话和按住说出来的走同一条路。

        返回 False＝没受理（语音没起来 / 课件还在读），输入框别把字清掉（审查问题 30）。
        """
        if self._ask_box is not None:
            # 那张备用卡片可能也还开着（人是先点开卡片、又来这行打字的）。
            # 关掉它但不还焦点：这会儿焦点正该留在输入框里，方便连着问
            self._ask_box.close()
            self._ask_box = None
        question = text.strip()
        if not question:
            return True
        if self._voice is None:
            self._show_notice("语音还在准备，稍等一下")
            return False
        return self._voice.ask_text(question, self._page_for_answer())

    def _about_text(self) -> str:
        lesson = os.path.basename(self._file) if self._file else "还没打开"
        page = f"第 {self._page} 页" if self._page else "未放映"
        entry = hotkey_label(self._settings.hotkey)
        hotkey = f"按住{entry}可以问" if entry != "未设置" else "右键「设置…」里可以配快捷键"
        return (
            f"{TITLE} {__version__}\n\n"
            f"文件：{lesson}\n"
            f"页码：{page}\n"
            f"{hotkey}\n\n"
            f"设置和数据都在：{data_dir()}"
        )

    def _open_settings(self) -> None:
        if self._win is None:
            return
        if self._dialog is not None and self._dialog.alive:
            self._dialog.show()      # 已经开着就提到前面
            return
        from .settings_ui import SettingsDialog

        self._dialog = SettingsDialog(self._win.hwnd, self._apply_settings, self._settings)
        try:
            self._dialog.show()
        except OSError as exc:
            log(f"设置窗打不开 {type(exc).__name__}: {exc}")
            self._dialog = None
            self._show_notice("设置窗打不开，看日志")

    def _apply_settings(self, changes: dict[str, Any]) -> None:
        """设置窗点了保存：能当场生效的立刻生效，要重开的明说。"""
        before = self._settings
        # 设置窗交回的是 Settings 属性名，按与读盘同一张表贴上去，不再手抄一遍。
        self._settings = apply_setting_changes(before, changes)
        self._hot_down = False
        self._bar_origin: tuple[int, int] | None = None
        # 状态音不在 needs_restart 那批里（它不影响下一句回答），但也不该逼老师
        # 重启才生效——右键那条删掉之后，这里是它唯一的开关，改完当场就要认。
        sound = getattr(self, "_sound", None)
        if sound is not None:
            sound.enabled = self._settings.sound
        log(f"设置已保存 {describe_settings(self._settings)}")

        # 声音、模型、人设、提示词都藏在管线开工时领走的那份配置里：
        # 不重启换不过来，老师保存了却没生效，跟没保存一样气人。
        # 重启后 voice_ready 会自动把手上这份课件按新口径重挂一遍。
        if needs_restart(before, self._settings):
            self._restart_voice()

        if self._settings.avatar != before.avatar:
            # 窗口尺寸是启动时按形象尺寸算死的（缩放不改窗口，才不会闪），
            # 所以换形象只能重开
            message_box(
                0,
                "换形象已经存好了，重开桌宠才看得到：右键退出，再双击启动。",
                TITLE,
            )
        else:
            self._show_notice("设置已保存")

    def _restart_voice(self) -> None:
        """换 Key 或音色：旧的必须先关，否则两条管线抢麦克风。"""
        old = self._voice
        self._voice = None
        # 对话记录跟着老师走，不跟着语音对象走：改个音量保存，不该忘了刚才聊了什么（审查问题 25）
        history = getattr(old, "history", None)
        self._voice_history = history() if callable(history) else getattr(self, "_voice_history", [])
        # 旧语音连同它手里的课件一起作废：新语音要重读，读好之前会话不能报"已就绪"，
        # 否则这几秒里提问会落进新语音的通用模式（N1）。
        self._sess().clear_loaded()
        self._pending_file = None
        if old is not None:
            old.close()
        # 正在「我想想 / 正在说」时改设置：先把脸和条归位，别等一个不会来的收尾事件
        self._state = "idle"
        if self._bar is not None:
            self._bar.set_state("idle", time.monotonic())
        self._paint_status()
        threading.Thread(target=self._boot, name="pet-boot", daemon=True).start()

    def _press(self) -> None:
        if self._voice is None:
            self._show_notice("语音还在准备，稍等一下")
            return
        self._voice.press()
        if self._bar is not None:
            self._bar.set_recording(True)

    def _release(self) -> None:
        if self._bar is not None:
            self._bar.set_recording(False)
        if self._voice is None:
            return
        self._voice.release(self._page_for_answer())

    def close(self) -> None:
        self._stop.set()
        if self._bar is not None:
            self._bar.close()
            self._bar = None
        self._bar_drop = None
        if self._ask_box is not None:
            self._ask_box.close()
            self._ask_box = None
        if self._prep_panel is not None:
            self._prep_panel.close()
            self._prep_panel = None
        voice = self._voice
        self._voice = None
        if voice is not None:
            voice.close()

    # ---------- 后台线程 ----------

    def _boot(self) -> None:
        try:
            voice = PetVoice(
                self._settings, self._queue.put,
                gate=self._voice_gate, current=self._voice_current,
                note_for=lambda path: self._sess().note_for(path),
                materials=lambda: self._sess().materials,
                failed_notice=lambda: self._sess().failed_notice(),
                history=getattr(self, "_voice_history", None),
            )
        except ProviderError as exc:
            # 配置不对（平台名坏、能力没声明、没填 Key）不是网络抖动：重开一次也不会有用。
            # 缺 Key 直接说「请填 Key」并打开设置窗——「稍后重开」是句假话（审查问题 29）。
            log(f"语音初始化失败 {type(exc).__name__}: {exc}")
            if exc.kind in ("other", "auth"):
                self._queue.put({"type": "settings_needed", "message": str(exc)})
            else:
                self._queue.put({"type": "notice", "message": "语音没起来，稍后重开一次"})
            return
        except Exception as exc:
            log(f"语音初始化失败 {type(exc).__name__}: {exc}")
            self._queue.put({"type": "notice", "message": "语音没起来，稍后重开一次"})
            return
        log("语音就绪")
        voice.warm()
        self._queue.put(("voice_ready", voice))

    def _watch(self) -> None:
        """盯着 PowerPoint/WPS：课件打开就读文字，页码（放映或编辑）变了就报给界面。

        COM 归口：`GetActiveObject` 挂上的实例只在这个线程里用，退出前也在这个
        线程里放掉（`show.reset()`）——代理不能活到 `CoUninitialize` 之后。

        对方冷启动/正在打开课件时，COM 会连续把调用打回来；`show.poll()` 用
        `None` 表示"这一拍问不出来"，这里保留上一次读数，不推进防抖——否则
        课件正在打开的那几秒会被误判成"已关闭"。
        """
        import pythoncom

        from . import show

        pythoncom.CoInitialize()
        latch = FileLatch()
        state: tuple[int | None, bool] | None = None
        last_open = 0.0
        try:
            while not self._stop.is_set():
                try:
                    snapshot = show.poll()
                    if snapshot is not None:
                        last_open, state = self._watch_step(
                            show, snapshot, latch, state, last_open
                        )
                except Exception as exc:
                    # 盯课件是这个线程唯一的活：一次意外只能记一笔，不能把它带走
                    log(f"盯课件出错 {type(exc).__name__}: {exc}")
                self._stop.wait(0.4)
        finally:
            show.reset()
            pythoncom.CoUninitialize()

    def _watch_step(
        self, show: Any, snapshot: tuple[str | None, int | None, bool],
        latch: FileLatch, state: tuple[int | None, bool] | None, last_open: float,
    ) -> tuple[float, tuple[int | None, bool] | None]:
        """吃掉一次有效读数：文件、页码、放映态。返回（下次问双开的时间，新状态）。"""
        file, page, showing = snapshot
        # 双开的另一份要隔一会儿才问一次：枚举 Presentations 比读一个窗口贵
        if time.monotonic() - last_open > 2.0:
            last_open = time.monotonic()
            try:
                self._open_now = show.open_files()
            except Exception:  # 读不到就当没有，别断掉盯课件的线程
                self._open_now = []

        changed, stable = latch.update(file)
        if changed:
            log(f"读到课件 {stable}" if stable else "课件已关闭")
            self._queue.put(("file", stable))

        # 防抖窗口内（file 读不到、但课件还认着）：页码保留上一帧，
        # 不然卡片会先闪成“已打开课件 · 按 F5 放映”，再跳回来。
        if file is None and stable is not None:
            return last_open, state

        current = (page, showing)
        if current != state:
            state = current
            log(f"页码 {current[0]} 放映中={current[1]}")
            self._queue.put(("page", current[0], current[1]))
        return last_open, state

    # ---------- 状态 ----------

    def _handle(self, event: Any) -> None:
        if isinstance(event, tuple):
            kind = event[0]
            if kind == "page":
                self._page, self._showing = event[1], event[2]
                self._sess().set_page(self._page)
                self._sess().watch(self._file, self._showing)
                if self._file and self._showing:
                    sess = self._sess()
                    # 读不上那份不重读（它已退回通用问答）：放映中每翻一页都会走到这里，
                    # 不挡就是每页弹一次「课件读不了」（审查问题 6）
                    if sess.status == "failed" and sess.loaded_path == self._file:
                        pass
                    elif sess.status != "ready" or sess.loaded_path != self._file:
                        self._load_current(self._file)
                self._sync_prep_panel()
            elif kind == "file":
                self._file = event[1]
                self._pending_file = event[1]
                if event[1]:
                    self._sess().watch(self._file, self._showing)
                else:
                    self._showing = False
                    self._sess().set_page(None)
                    self._sess().watch(None, False)
                # 换了文件，标签高亮当场跟过去，不等一秒兜底刷新
                self._refresh_tags()
                self._sync_prep_panel()
                if event[1]:
                    self._load_current(event[1])
            elif kind == "voice_ready":
                self._voice = event[1]
                # 新语音手里没有课件：按会话当前重挂。不能只认 _pending_file——拖入的
                # 文件从不写它，它只残存旧的打开/放映事件，会把当前换回旧文件（N1）。
                sess = self._sess()
                target = sess.path or sess.prepared or self._pending_file
                self._pending_file = None
                if target:
                    self._load_current(target)
                # 语音迟到：刚才被挡下的那笔备课，现在自己接着跑，不用老师再点
                waited, self._prep_waiting = self._prep_waiting, None
                if waited is not None:
                    self._apply_prep(waited)
            elif kind == "dropped":
                self._intake(list(event[1]))
            elif kind == "intaked":
                self._apply_intake(event[1])
            elif kind == "update":
                self._on_update_event(event[1])
            self._paint_status()
            return

        kind = event.get("type")
        if kind == "turn_start":
            self._answer_spoken = ""
            return
        if kind == "answer":
            # 完整答案收口：条上已经送去念了多少字也记着，没念完的那段由条自己留着显示
            # （念没念出声由条判：一声没响就把全文留下）。
            bar = getattr(self, "_bar", None)
            if bar is not None:
                bar.set_answer(
                    str(event.get("text") or ""),
                    getattr(self, "_answer_spoken", ""),
                )
            return
        if kind == "lesson":
            sess = self._sess()
            event_epoch = event.get("epoch")
            voice_epoch = getattr(self._voice, "load_epoch", None)
            if (
                event_epoch is not None
                and voice_epoch is not None
                and event_epoch != voice_epoch
            ):
                # 已经 detach/换过一轮挂载：排队里迟到的旧结果不许写回会话
                log("丢弃过期挂载结果")
                return
            if event.get("ok"):
                lesson = event.get("lesson")
                stray = self._lesson_matches_desk(lesson) if lesson is not None else ""
                if stray:
                    # 读的期间资料被删了，旧任务回来还带着已移出的文件：结果作废重读（B1/B4）
                    log(f"挂载结果含已移出资料，丢弃重读 {os.path.basename(stray)}")
                    if self._voice is not None:
                        detach = getattr(self._voice, "detach_lesson", None)
                        if detach is not None:
                            detach()
                    sess.clear_loaded()
                    target = sess.path or sess.window_file
                    if target:
                        self._load_current(target)
                    self._paint_status()
                    return
                sess.mark_loaded(
                    str(event.get("path") or ""), event.get("version"), lesson,
                )
            else:
                sess.mark_failed(str(event.get("path") or ""))
            self._paint_status()
            return
        if kind == "state":
            was = self._state
            state = str(event.get("state", "idle"))
            self._state = STATE_ALIAS.get(state, state)
            if self._state == "idle" and was == "speaking":
                # 说完一句，轻轻点一下头收口；比直接切回待机自然
                self._flash("nod", hold=0.6)
            if self._state in ("thinking", "listening"):
                # 新一轮开始：上一轮的脸不能借着这一轮再冒出来，等新语气重新给。
                self._face = ""
                self._face_until = 0.0
            elif self._face and self._state == "idle":
                # 说话时先记着，等嘴停了再露；这里重新计时，长回答说完也看得到。
                self._face_until = time.monotonic() + FACE_HOLD_S
            if self._state != was:
                # 状态真变了才重算那一行。音频每开始一块都会发「说话中」：
                # 一样的 state 也重画的话，一秒钟要算几百遍长文件名的宽度，
                # 界面线程就被拖死（2026-12-22 卡死根因）。
                self._paint_status()
            if self._bar is not None:
                self._bar.set_state(self._state, time.monotonic())
        elif kind == "tone":
            face = face_for_tone(str(event.get("tone", "")))
            if face:
                self._face = face
                if self._state in ("idle", "listening"):
                    self._face_until = time.monotonic() + FACE_HOLD_S
        elif kind == "level":
            self._level = float(event.get("value", 0.0))
            raw_rms = event.get("rms")
            self._rms = float(raw_rms) if raw_rms is not None else None
            self._level_at = time.monotonic()
            self._has_level = True
        elif kind == "notice":
            message = str(event.get("message", ""))
            # 刚拖进来、备课框正排着两秒后自动开读：这句「这一课没备课」马上会被
            # 「准备好了」顶掉，闪一下只会让老师以为白拖了（真机走查 2026-12-22）。
            if message.startswith("这一课没备课"):
                panel = getattr(self, "_prep_panel", None)
                if panel is not None and getattr(panel, "waiting_for_turn", False):
                    return
            if message.startswith("没听清"):
                self._flash("confused", "thinking")
                self._beep("confused", quiet=getattr(self, "_state", "idle") == "speaking")
            seconds = event.get("seconds")
            limit = event.get("limit")
            self._show_notice(
                message,
                limit=int(limit) if limit else 30,
                seconds=float(seconds) if seconds else 4.0,
            )
        elif kind == "settings_needed":
            # 后台线程不能直接碰界面：这里已经在主线程里，摆窗、提示都安全。
            message = str(event.get("message", ""))
            self._show_notice(message, limit=44, seconds=10)
            self._waiting_setup = True
            self._open_settings()
        elif kind == "prep_progress":
            self._flash("working", "thinking")
            done, total = int(event.get("done", 0)), int(event.get("total", 0))
            panel = self._prep_panel
            if panel is None or not panel.progress(done, total):
                self._show_notice(f"备课中：已读 {done}/{total} 页")
        elif kind == "prep":
            message = str(event.get("message", ""))
            ok = bool(event.get("ok"))
            cancelled = bool(event.get("cancelled"))
            sess = self._sess()
            panel = self._prep_panel
            if ok and not sess.materials and getattr(self, "_prep_stale", False):
                # 桌上已经删光：这一轮读的是删之前的清单，结果不要（D32/D35）
                if panel is not None and panel.alive:
                    panel.finish(False, "桌上的资料已经清空了", cancelled=True)
                return
            if ok and self._prep_round_is_stale():
                # 这一轮读的还是删之前的清单：结果不作数，按桌上现况立刻重备
                self._reprep_from_desk()
                return
            if ok:
                self._prep_stale = False
                main = str(event.get("main") or "")
                # 记进"这一摊"：备好的是哪份、这份笔记（笔记只活在 session 里）
                sess.mark_prepared(main or None, event.get("note"))
            took = panel is not None and panel.finish(ok, message, cancelled=cancelled)
            if not took:
                if ok:
                    self._show_notice(f"已备好：{message}")
                else:
                    # 框在、但上一轮的结果被它挡在门外（它在排队等下一轮）：
                    # 把那句「读完接着读」换成实情，别让框里留着假话
                    if panel is not None and panel.alive:
                        panel.say(message or "这次备课没成，清单还在")
                    # 框不在时，失败/取消只有这条卡片；四秒、三十字太容易被漏掉
                    self._show_notice(message or "这次备课没成，清单还在",
                                      seconds=8, limit=60)
            if ok:
                # 框自己排了下一轮就别再排；没排（框关了 / 被 hold 挡住）才轮到桌宠补
                if not (took and getattr(panel, "has_next", lambda: False)()):
                    self._reprep_desk_grown()
            elif sess.materials and (
                self._prep_round_is_stale() or self._desk_has_new_files()
            ):
                # 这一轮没成，但桌上已经变了（删过资料、或读完前又拖了新资料）：
                # 按现况/新清单接着备，不能让新拖的那份永远没人读（B1/B3）
                if self._prep_round_is_stale():
                    self._reprep_from_desk()
                else:
                    self._reprep_desk_grown()
            else:
                # 没得再备了：别让“资料刚变了”一直挡着提问，也别把状态留在加载中
                sess.clear_materials_dirty()
                self._prep_stale = False
                if self._voice is not None:
                    detach = getattr(self._voice, "detach_lesson", None)
                    if detach is not None:
                        detach()
                if sess.path and sess.status != "failed":
                    # 备课没成也不能只剩当前这一份/退成通用问答：按桌上资料
                    # 无笔记兜底重挂当前这份（B1/B3/B6 的失败收口）
                    if sess.status == "loading" and sess.loaded_lesson is None:
                        sess.clear_loaded()
                    self._load_current(sess.path)
                elif sess.path and sess.status == "loading" and sess.loaded_lesson is None:
                    sess.clear_loaded()
        elif kind == "prepared":
            if getattr(self, "_prep_stale", False):
                return      # 上一轮的结果不作数：等按现况重备的那一轮
            self._flash("ready", "happy")
            self._beep("ready", quiet=getattr(self, "_state", "idle") == "speaking")
            self._apply_prepared(
                str(event.get("main") or ""), str(event.get("folder") or "")
            )
        elif kind == "ask":
            self._open_ask_box(str(event.get("hint", "")))
        elif kind == "command":
            self._run_command(str(event.get("name") or ""))
        elif kind == "citations":
            bar = getattr(self, "_bar", None)
            if bar is not None:
                bar.set_refs(str(event.get("text") or ""))
        elif kind == "sentence":
            text = str(event.get("text") or "")
            self._answer_spoken = getattr(self, "_answer_spoken", "") + text
            bar = getattr(self, "_bar", None)
            if bar is not None:
                bar.feed_sentence(text)
        elif kind == "spoken":
            if self._bar is not None:
                self._bar.learn_rate(int(event.get("chars") or 0),
                                     float(event.get("seconds") or 0.0))
        elif kind == "error":
            self._flash("sorry", "sad")
            self._beep("sorry")
            message = str(event.get("message") or "").strip()
            if message:
                # 四类失败各自的“下一步”要能看全：条上一行会横向滚，按整句放行
                self._show_notice(message, limit=max(36, len(message)))
            # 没出声就断了：已经吐出来的字是老师唯一看得到的，别跟着报错一起消失
            bar = getattr(self, "_bar", None)
            said = getattr(self, "_answer_spoken", "")
            if bar is not None and said and not bar.heard_audio():
                bar.set_answer(said, "")

    def _apply_prepared(self, main: str, folder: str = "") -> None:
        """备课完成：没人在放映就挂主讲件；有人正放别的，只装资料不抢。

        放映优先：老师在讲台上放到哪份，就以哪份为准，不能因为后台
        备完一份课件，把屏幕上正讲的课换掉。
        没有课本（这一课只有资料）：挂文件夹，问哪段按问题去里面捞。
        """
        if self._voice is None:
            return
        from . import prep

        sess = self._sess()
        # 备课是后台活，不许抢老师最后一次动作定的"当前"（B5）：
        # 当前还有哪份就刷新哪份，当前空着才用刚备好的主讲件（B6 之后也靠它）
        target = sess.path
        if target:
            self._load_current(target)
        elif main:
            if self._showing and self._file and not prep.same_file(self._file, main):
                log(f"备课完成，正在放映另一份，先不挂：{main}")
                return
            self._load_current(main)
        elif folder:
            self._load_current(folder)
        # 备课期给大文件补的章地图已经进缓存：非 pptx/pdf 不会因此重挂，
        # 得让当前这摊材料重拼一次，这轮提问才看得见地图（D2）
        refresh = getattr(self._voice, "refresh_prompt", None)
        if refresh is not None:
            refresh()

    def _beep(self, name: str, *, quiet: bool = False) -> None:
        """出一声。半构造（单测）时没有音效组件，安静跳过——不能为了"叮"一声炸掉课堂。"""
        sound = getattr(self, "_sound", None)
        if sound is not None:
            sound.play(name, quiet=quiet)

    def _available(self) -> dict:
        """形象包里有哪些脸。半构造（单测里用 object.__new__）时没有包，返回空——
        不换脸，但也不该炸在属性缺失上。"""
        pack = getattr(self, "_pack", None)
        return pack.states if pack is not None else {}

    def _flash(self, *names: str, hold: float = FACE_HOLD_S) -> None:
        """临时换张脸，`hold` 秒后自己收回待机。

        名字按"首选、次选、兜底"给一串，由 `first_face` 挑包里真有的那张：
        用户只画了 8 张也能跑，缺的时机表现成"没反应"，不报错、不崩。

        **说话中也得弹得出来**：`_face` 那条路只在 idle/listening 生效（见 `_frame`），
        说话中要换脸就会被吞掉。所以说话中改走 animator 的覆盖态；
        代价是那段时间嘴定格，所以**时长要按 `OVERRIDE_HOLD_MAX_S` 封顶**——
        3.5 秒的手势在 idle 里没问题（静态摆姿势），在说话中就是"嘴冻住 3.5 秒"，
        比手势还扎眼。
        """
        face = first_face(self._available(), *names)
        if not face:
            return
        if getattr(self, "_state", "idle") == "speaking":
            self._avatar.override(face, time.monotonic(), min(hold, OVERRIDE_HOLD_MAX_S))
            return
        self._face = face
        self._face_until = time.monotonic() + hold

    def _show_notice(
        self, message: str, *, limit: int = 30, seconds: float = 4.0
    ) -> None:
        """一条临时提示。整条替换那行字，不另开一行。

        默认 4 秒；书目这类要看清的内容会要求多留一会儿。
        """
        text = message.strip() or "出了点小问题"
        if len(text) > limit:
            text = text[: limit - 1] + "…"
        self._notice = text
        self._notice_until = time.monotonic() + seconds
        if self._bar is not None:
            self._bar.notice(text, seconds=seconds)
        else:
            self._text = text

    def _paint_status(self) -> None:
        """把"常态那行字"交给条。真正画到屏幕上仍然是下一帧的事。"""
        deck = self._current_deck()
        text, tone = status_label(
            state=self._state,
            page=self._page,
            has_file=deck is not None,
            showing=self._showing,
            deck=os.path.basename(deck) if deck else None,
        )
        other = self._other_deck()
        if other:
            # 双开时说一句：说出来就不叫猜了，右键能切
            text = f"{text} · 还开着《{os.path.basename(other)}》"
        self._text = text
        if self._bar is not None:
            self._bar.set_base(text, tone)


def run_pet(settings: Settings) -> int:
    if not acquire_single_instance():
        wake_existing_pet()
        return 0
    from . import agent_memory

    # 说明书教老师改 `记忆.md`（它的档案），所以第一次启动得先把这个文件落下去：
    # 不落，老师照着说明去找就扑空。模板全是括号占位，等于没写，不进提示词。
    agent_memory.ensure_files()
    PetWindow(settings).run()
    return 0
