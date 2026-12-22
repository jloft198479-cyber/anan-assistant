"""角色脚下那条横条：一句话的字幕轨 + 话筒 + 抽屉 + 打字行。

## 为什么和角色分成两扇窗

条和角色**必须**分成两个窗口，不是为了好看，是因为三件事都按"角色那张图多大"
算好了：接文件的吸附盘、拖动的命中区、窗口位置的记忆。条一旦画进角色窗口，
窗口尺寸就变了，这三样全要重算，而它们都是在真机上一点一点试出来的。
所以条自己一扇窗，贴在角色脚下，位置只在 `follow()` 一处算。

## 为什么条、输入框、候选窗各是一扇窗

打字必须是原生 EDIT，而打算保住圆角抗锯齿的条只能是逐像素透明的分层窗——
分层窗里放不了子窗口，这是 Windows 的死规矩，不是设计取舍。所以打字框单开
一扇小平窗：它本来就是一整块平底圆角矩形，不需要跟着条逐像素合成。命令候选窗
是系统 LISTBOX，也只能独立开窗。位置全部只在 `follow()` 一处算。

以前那种"点了条就打不进字"，根子不在两扇窗，而在打字框当时挂在角色窗名下
（owned window）：一激活它，系统把角色窗带成了前台，键盘就落不到 EDIT 上。
现在打字框是**没有主人**的独立窗，条自己不抢前台（分层窗是 NOACTIVATE），
点条只做一件事——把键盘交给打字框。焦点从头到尾只有 EDIT 一处。

## 这条上的字在扮演什么（优先级从高到低）

1. **临时提示**（4 秒）：刚发生的事，比如"点到：张三"
2. **字幕**：它正在说的话，出现哪句显示哪句，说完停 3 秒再让位
3. **没念完的文字**：口播有上限，剩下的字留在同一条上——念到的位置插一个 ▶，
   鼠标滚轮在条上横向挪，没念的部分就在眼前；30 秒后让回页码。
4. **进程**：正在听 / 我想想 / 我走神了
5. **课件位**：常态，《课件名》· 第 N 页

字幕盖掉页码是**故意的**：老师提问那 20 秒里页面不会自己动（她刚按过翻页笔），
答完页码原样回来。让位只让一次问答的时间，换的是"随口能问"。

## 为什么字幕要自己算时间

语音是一句一句送进合成器、再一块一块播出来的：`sentence` 事件在**送去合成**时
就到，比真正播出早好几句。所以字幕不能跟着事件翻页，得跟着"播放时钟"走：
第一块声音响起时开表，按每句字数分配时长，取当前那一句。语速用每轮实测的
「字数 ÷ 播放秒数」校准，下一轮更准。

## 为什么颜色只有这几个

玄毛底、奶白字、金＝它在动、红＝唯一的告警色。**同一时刻，一条上最多一个彩色
元素**——录音时话筒是金的，文字就退回奶白；思考时文字是金的，话筒就退回奶白。
两个都亮，老师就不知道往哪看。
"""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import aa
from .avatar.scene import font
from .avatar.window import (
    LayeredWindow,
    cursor_pos,
    foreground_window,
    give_back_focus,
    set_pointer,
    window_is_above,
    window_scale,
    work_area_at,
)
from .composer import InputLine

# ---------- 尺寸（逻辑像素，1.0 缩放下的真实像素） ----------

BAR_W = 260
BAR_H = 42
RADIUS = BAR_H // 2
MIC_D = 30
MIC_L = 6                    # 话筒圆离条左边的距离
ARROW_D = 22
ARROW_R = 6                  # 箭头离条右边
TEXT_L = MIC_L + MIC_D + 10
TEXT_R = ARROW_R + ARROW_D + 6
TEXT_W = BAR_W - TEXT_L - TEXT_R

TEXT_PX = 13                 # 那一行字的字号

DRAWER_GAP = 4               # 条与输入条之间的缝：贴着条长出来，别像两块东西
DRAWER_PAD = 12              # 输入条左右留白
FIELD_L = DRAWER_PAD         # 输入框顶到左边：2026-11-01 起没有「+」了
                             # （资料只走拖拽，一个入口，不再养第二个）
INPUT_H = 30                 # 输入框本体高（原生 EDIT 的窗口高）
INPUT_STRIP_PAD = 6          # 输入条上下留白
INPUT_STRIP_H = INPUT_H + INPUT_STRIP_PAD * 2   # 42：和胶囊一样高
POPUP_GAP = 4                # 命令候选窗离输入框的缝

# 打字行（composer）：条下面一整条，只有输入框（回车发送，不再放发送圆）。
COMPOSER_PX = 13
FIELD = (30, 22, 15)                 # 输入框的底：比胶囊再暗一档，像刻进去的
FIELD_RIM = (52, 41, 29)             # 输入框那圈边：比胶囊亮一档，和内描边同族
CUE = "问我一句，回车发送"

# ---------- 文件标签条（语音条上方那一行） ----------

TAG_H = 22                   # 标签本体的高
TAG_GAP = 8                  # 标签与语音条之间的缝：22 + 8 = 30，窗口只长这么高
TAG_TOP = TAG_H + TAG_GAP
TAG_PAD = 8                  # 标签左右内边距
TAG_SPACE = 6                # 标签之间的缝
TAG_PX = 12                  # 标签字号
TAG_CROSS = 12               # 错号那一格。**常驻留位**：只在悬停时画出来，
                             # 但宽度一直占着，否则鼠标一划过整行就往左挤一下
TAG_HOVER_S = 0.4            # 鼠标贴近这么久才弹全名气泡（划过去不算）
TAG_TIP_PAD = 7              # 气泡内边距
TAG_TIP_PX = 12              # 气泡字号
TAG_TIP_MAX = 300            # 气泡最宽：文件名再长也截断，不铺半屏

MARGIN = 12                  # 窗口四周留白：给阴影和抗锯齿留的

WIN_W = BAR_W + MARGIN * 2
WIN_H = MARGIN * 2 + TAG_TOP + BAR_H + DRAWER_GAP + INPUT_STRIP_H

# ---------- 色（全部取自这只土拨鼠身上） ----------

BG = (35, 26, 18, 242)                 # 玄毛，0.95 不透明
LINE = (255, 244, 225, 40)             # 0.16 描边
INK = (246, 236, 220, 255)             # 奶白：正文
DIM = (184, 166, 143, 255)             # 灰颊毛：弱信息
GOLD = (244, 180, 26, 255)             # 金滚边：它在动
ROBE = (216, 43, 28, 255)              # 袍红：唯一告警色
HONEY = (255, 233, 176, 255)           # 奶黄：说过的事
DARK = (36, 28, 20, 255)               # 深棕：亮色圆里的图标

TONE = {"dim": DIM, "ink": INK, "gold": GOLD, "warn": ROBE, "honey": HONEY}

# ---------- 时间 ----------

NOTICE_S = 4.0               # 临时提示占这一行多久
HOLD_S = 3.0                 # 说完最后一句，字幕多留一会儿
REFS_HOLD_S = 8.0            # 回答出处（参考页/资料）说完后留多久：比最后一句多待一会儿
ANSWER_HOLD_S = 30.0         # 没念完的全文字留在条上多久（滚轮一碰就续 5 秒）
ANSWER_WHEEL_PX = 48         # 滚轮一格挪多少像素
BLINK_S = 0.5                # 交还页码时闪两下的总时长
PULSE_S = 1.3                # 录音时金圈脉冲一轮
CHARS_PER_S = 5.2            # 中文口播的默认语速，之后按实测校准
SENTENCE_GAP_S = 0.18        # 句间停顿也占时间，不补就会越算越早
SCROLL_SPEED = 26.0          # 字幕超宽时每秒挪多少像素
CLICK_SLOP = 4               # 位移不超过 4 个逻辑像素算"点一下"，超过算"在拖窗口"
                             # （真机上乘显示缩放：150% 屏上按 6 个物理像素判，
                             #  不然条看着比别处小、手抖却先到阈值，点一下就把人拖走）
VK_UP = 0x26                 # 候选窗里上移一格
VK_DOWN = 0x28               # 下移一格
VK_RETURN = 0x0D             # 回车＝执行选中的命令
VK_ESCAPE = 0x1B             # Esc＝只关候选窗（再按一次才收起输入条）

POINTER_CONTROLS = ("mic", "arrow", "text")   # 这些地方出手型


def _spoken_end(full: str, spoken: str) -> int:
    """已念的字对齐到完整答案里的真实下标（空白不算差异）。

    句间空格被 `SentenceBuffer` strip 掉了：`spoken` 是 "A。B。"，`full` 可能是
    "A。 B。"。按裸 `len` 相减会把最后那个空格算成"没念"，白占条 30 秒。
    两边去掉空白后逐个对：对到哪儿，`full` 里的下标就是哪儿。
    """
    if not spoken:
        return 0
    target = "".join(spoken.split())
    index = 0
    matched = 0
    while index < len(full) and matched < len(target):
        char = full[index]
        if char.isspace():
            index += 1
            continue
        if char != target[matched]:
            return index          # 对不上就停在已经对上的位置，宁可少算
        index += 1
        matched += 1
    while index < len(full) and full[index].isspace():
        index += 1
    return index


class _Speech:
    """"现在说到哪一句"——跟着播放时钟走，不跟事件走。"""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.rate = CHARS_PER_S
        self.t0: float | None = None
        self.hold: str = ""
        self.hold_until = 0.0
        # 口播有上限：完整答案 + 已经念到哪。没念完的部分留在同一条上，不另开窗。
        self.full = ""
        self.spoken_until = 0
        self.answer_scroll = 0       # 滚轮在条上横向挪了多少像素
        self.refs = ""               # 这一轮的参考出处（如「参考：第 3 页」）

    def reset(self) -> None:
        """新一轮开口：上一轮的字、上一轮的时钟全部作废。"""
        self.texts.clear()
        self.t0 = None
        self.hold = ""
        self.hold_until = 0.0
        self.full = ""
        self.spoken_until = 0
        self.answer_scroll = 0
        self.refs = ""

    def push(self, text: str) -> None:
        clean = " ".join(text.split())
        if clean:
            self.texts.append(clean)

    def set_answer(self, full: str, spoken: str) -> None:
        """收口：记下完整答案和老师**听到**的字，没听到的部分才留在条上。

        已念的字按**完整答案里的真实下标**对齐（忽略空白差异）：SentenceBuffer
        会 strip 句间空格，直接拿 len() 比会把"全念完"误判成没念完。

        这一轮从没响过（`t0` 还是 None：没配语音、合成挂了、扬声器打不开）时，
        递进来的 `spoken` 只是「送进合成的字」，老师一个都没听到——整段都算没念完，
        不然这些轮次一个字都看不到。
        """
        self.full = full or ""
        self.spoken_until = _spoken_end(self.full, spoken or "") if self.t0 is not None else 0
        self.answer_scroll = 0

    def answer_visible(self) -> bool:
        """有没有"没念到"的字——有才占这条，短回答不占。"""
        return bool(self.full) and self.spoken_until < len(self.full)

    def answer_text(self) -> str:
        """完整答案 + 一个 ▶ 标在念到的地方（▶ 后面的就是没念的）。"""
        if not self.answer_visible():
            return ""
        if not self.spoken_until:
            return self.full           # 一个字都没听到：没有「念到哪儿」可标
        return f"{self.full[:self.spoken_until]} ▶ {self.full[self.spoken_until:]}"

    def start(self, now: float) -> None:
        """第一块声音真的响了，才开表。早开表会整体提前一句。"""
        if self.t0 is None:
            self.t0 = now

    def end(self, now: float) -> None:
        if self.answer_visible():
            # 没念完的字比最后一句更值得看：把整轮答案留在条上，给足阅读时间
            self.hold = ""
            self.hold_until = now + ANSWER_HOLD_S
            return
        if self.refs:
            # 说完了：把出处亮出来（不念），多留几秒
            self.hold = self.refs
            self.hold_until = now + REFS_HOLD_S
            return
        if self.texts and self.t0 is not None:
            self.hold = self.texts[-1]
            self.hold_until = now + HOLD_S

    def learn(self, chars: int, seconds: float) -> None:
        """用这一轮的实际时长校准语速：真实声音比任何默认值都准。"""
        if chars >= 8 and seconds >= 1.0:
            self.rate = min(9.0, max(3.0, 0.5 * self.rate + 0.5 * chars / seconds))

    def current(self, now: float) -> str:
        if not self.texts or self.t0 is None:
            return ""
        elapsed = now - self.t0
        acc = 0.0
        for text in self.texts:
            acc += len(text) / self.rate + SENTENCE_GAP_S
            if elapsed < acc:
                return text
        return self.texts[-1]

    def holding(self, now: float) -> str:
        if now >= self.hold_until:
            return ""
        if self.answer_visible():
            return self.answer_text()
        return self.hold


def input_field() -> tuple[int, int, int, int]:
    """输入框在输入条里的那一格（屏幕摆位和底色绘制共用这一份数）。"""
    return (FIELD_L, INPUT_STRIP_PAD,
            BAR_W - FIELD_L - DRAWER_PAD, INPUT_H)


class ChatBar:
    """一条横条 + 拉开时贴着它的输入条。窗口可以晚点创建，渲染不依赖窗口。"""

    def __init__(self) -> None:
        self._win: LayeredWindow | None = None
        self._input: InputLine | None = None    # 输入框那扇小平窗（见 composer.py）
        self._previous = 0                      # 打开输入条前谁在前台：收起时还给它
        self._foreground = 0                    # 最近一次看到的前台窗口（我们的不算）

        # 内容
        self._base = ("", "dim")
        self._notice = ""
        self._notice_until = 0.0
        self._hint = ""
        self._state = "idle"
        self._speech = _Speech()

        # 文件标签条：桌上摊着哪些文件。它只是 `Session.materials` 的一个视图，
        # 这里不留第二份账——该显示哪几份由 `tags.row` 现算。
        self._tags: Any = None
        self._tag_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        self._tag_boxes_key: tuple | None = None
        self._tip: Any = None                 # 悬停气泡那扇小窗
        self._tip_text = ""                   # 气泡里现在写的是什么（空＝没开）
        self._tip_at = 0.0                    # 鼠标贴上标签的时刻

        # 拉开状态：条本身不长高，只决定输入条出不出现
        self._open = False
        self._typing = False          # 键盘在输入框里：那一圈边亮成金色
        self._pulse_t = 0.0           # 录音金圈脉冲的起点时刻
        self._orient = "down"         # 往下开＝输入条在条下面；往上开＝在上面

        # 命令候选窗（打 `/` 时弹）。默认不选中：只打了个 `/` 就回车，
        # 绝不能拿第一条（重来）开刀。
        self._cmd_items: list[str] = []
        self._cmd_index = -1
        self._popup: Any = None

        # 交互
        self._recording = False
        self._hover = ""
        self._press_at: tuple[int, int] | None = None
        self._pressed = ""            # 按下时落在哪个控件上；松手就按它结账，不看落点
        self._slop_px = float(CLICK_SLOP)   # 点击/拖动的分界，按下时按当前屏定
        self._mic_down = False
        self._dragging = False
        self._arrow_angle = 0.0
        self._marquee_t0 = 0.0
        self._marquee_text = ""

        self._key: tuple | None = None
        self._bg_key: tuple | None = None
        self._bg: Image.Image | None = None

        # 回调，由桌宠接上
        self.on_press = None
        self.on_release = None
        self.on_toggle = None
        self.on_submit = None        # 输入框回车：把话交给桌宠
        self.on_drag = None
        self.on_drag_done = None
        self.on_tag = None           # 点标签：这一份设为课件
        self.on_untag = None         # 点错号：这一份从这一课里去掉
        self.on_more = None          # 点「+N」：开备课框看全单

    # ---------- 状态输入 ----------

    def set_base(self, text: str, tone: str = "dim") -> None:
        """常态那行字（课件位 / 进程）。`status_label` 算好交进来。"""
        self._base = (text, tone)

    def notice(
        self, text: str, now: float | None = None, *, seconds: float = NOTICE_S
    ) -> None:
        """临时提示：整条替换默认 4 秒，然后自己退回常态。

        书目这类要看清的内容会要求多留一会儿，时长由递过来的人定。
        """
        self._notice = text
        self._notice_until = (
            now if now is not None else time.monotonic()
        ) + seconds

    def hint(self, text: str) -> None:
        """拖文件悬在角色身上时的一句话。松手就撤，不留痕。"""
        self._hint = text

    def set_state(self, state: str, now: float) -> None:
        """听 / 想 / 说 / 闲。字幕的开关由它带。"""
        if state != self._state:
            self._state = state
            if state == "listening":
                self._speech.reset()      # 新一轮开口：上一轮的字不能再闪回来
                self._marquee_text = ""
            elif state == "thinking":
                self._speech.reset()
                self._marquee_text = ""
            elif state == "idle":
                self._speech.end(now)
        if state == "speaking":
            self._speech.start(now)

    def feed_sentence(self, text: str) -> None:
        """答案的一句。事件来得早，这里只排队，什么时候显示由时钟决定。"""
        self._speech.push(text)

    def set_refs(self, text: str) -> None:
        """这一轮的参考出处（参考：第 3 页、《教材》）：只显示，不念。"""
        self._speech.refs = (text or "").strip()

    def set_answer(self, full: str, spoken: str, now: float | None = None) -> None:
        """这一轮的完整答案 + 老师听到的字；没听到的部分留在同一条上。

        整轮没出声时没有「播完」那一拍替它开计时（扬声器打不开时条甚至早就
        归位了），所以得在这里就把字顶上条。
        """
        self._speech.set_answer(full, spoken)
        if self._speech.answer_visible() and not self.heard_audio():
            self._speech.hold_until = (
                time.monotonic() if now is None else now
            ) + ANSWER_HOLD_S

    def heard_audio(self) -> bool:
        """这一轮有没有真的响过：第一块声音到了才算，送进合成的不算。"""
        return self._speech.t0 is not None

    def learn_rate(self, chars: int, seconds: float) -> None:
        self._speech.learn(chars, seconds)

    # ---------- 窗口 ----------

    def attach(self, x: int, y: int) -> None:
        """建窗口。尺寸一次定死：之后只挪位置，不改大小。"""
        if self._win is not None:
            return
        win = LayeredWindow(WIN_W, WIN_H, x, y, "bar", quit_on_destroy=False)
        win.on_click = self._on_click
        win.on_release = self._on_release
        win.on_move = self._on_move
        win.on_capture_lost = self._on_capture_lost
        win.on_cursor = self._on_cursor
        win.on_wheel = self._on_wheel
        self._win = win

        field = input_field()
        self._input = InputLine(
            width=field[2], height=field[3], cue=CUE, px=COMPOSER_PX,
            bg=FIELD, fg=INK[:3], faint=DIM[:3],
            on_submit=self._accept_text,
            on_escape=self._escape,
            on_text=self._on_text,
            on_key=self._on_key,
            on_focus=self._input_focused,
            on_blur=self._input_blurred,
        )
        self._key = None
        self.tick(time.monotonic())

    def close(self) -> None:
        if self._input is not None:
            self._input.close()
            self._input = None
        self._close_popup()
        self._hide_tip()
        win, self._win = self._win, None
        if win is not None:
            win.destroy()

    def place_of(self, pet_x: int, pet_y: int, pet_w: int, pet_h: int,
                 screen_h: int | None = None) -> tuple[int, int, str]:
        """条该放哪：`(屏幕 x, 条上沿的屏幕 y, 拉开朝哪边长)`。

        抽成纯函数是为了能单测——位置算错在真机上只表现为"条飘了"，很难查。
        """
        bar_top = pet_y + pet_h - 2
        left = pet_x + (pet_w - BAR_W) // 2
        if self._open:
            if screen_h is None:
                # 只看桌宠脚下那块屏的下沿：副屏比主屏矮/高时，拿主屏高度判断朝向
                # 会让抽屉一头扎到屏幕外（D5）
                screen_h = work_area_at(left + BAR_W // 2, bar_top)[3]
            room_below = screen_h - (bar_top + BAR_H) - 6
            self._orient = "down" if room_below >= self._open_span() else "up"
        return left, bar_top, self._orient

    def _open_span(self) -> int:
        """拉开后从条底边再往下要占多少：只有一条输入框。"""
        return DRAWER_GAP + INPUT_STRIP_H

    def keep_above(self, other: int) -> None:
        """把这条压在人物上面：标签要盖在人物**前面**，不能躲到他背后。

        两个窗口都带 `WS_EX_TOPMOST`，谁最后被 SetWindowPos 谁在上面——创建
        顺序只是开局，人物一拖一放、菜单一开一关都可能翻过去。所以每帧对一次
        序，**顺序本来就对时什么都不做**（只花一次 `GetWindow`）。
        只插到人物正上方、不抢整条置顶队列的头：设置窗开着时它得留在条下面。
        """
        win = self._win
        if win is None or not other or window_is_above(win.hwnd, other):
            return
        win.place_above(other)

    def follow(self, pet_x: int, pet_y: int, pet_w: int, pet_h: int,
               screen_h: int | None = None) -> None:
        """贴着角色脚下。**全项目只有这一处**算条的位置。

        角色能放大缩小、还能被拖到屏幕任何角落，所以这里每帧都重算一次；
        拉开朝哪边也在这里定：脚下有地方就往下，没有就往上（遮腿不遮脸）。
        """
        win = self._win
        if win is None:
            return
        left, bar_top, _ = self.place_of(pet_x, pet_y, pet_w, pet_h, screen_h)
        win.move(left - MARGIN, bar_top - self._bar_top_in_buffer())
        # 打字框是另一扇窗，不会自己跟着走：和条同一个动作里挪，晚一帧就看得出
        self._place_input()
        self._place_popup()

    def tick(self, now: float) -> None:
        """一帧。只在画面真的变了的时候推，静止时一次都不推。"""
        win = self._win
        if win is None:
            return
        if self._hover:
            mx, my = cursor_pos()
            if not (win.x <= mx < win.x + WIN_W and win.y <= my < win.y + WIN_H):
                # 只清高亮，**不碰光标**：鼠标已经在别人窗口上了，
                # 这时候设光标等于把人家手型抢成箭头。
                self._hover = ""
        # 贴着标签超过 0.4 秒就弹全名。这件事跟"这一帧要不要重画"无关，
        # 所以放在 key 比较之前——帧没变的时候气泡照样得出现。
        self._hover_tick(now)
        # 记住"最近谁在前台"：鼠标点分层窗口的那一瞬，系统会把前台查成 NULL，
        # 等到拉开时再去问就已经问不到了。这里每帧记一次，拉开时用旧的。
        foreground = foreground_window()
        if foreground and foreground != win.hwnd:
            self._foreground = foreground
        text, tone = self._line(now)
        offset = self._marquee_offset(text, now)
        angle = self._arrow_angle_now(now)
        pulse = self._pulse(now)
        tags = self._tags.key() if self._tags is not None else ()
        key = (text, tone, offset, self._open, round(angle, 2), round(pulse, 2),
               self._recording, self._hover, self._pressed, self._typing, tags)
        if key == self._key:
            return
        self._key = key
        image = self.render(now)
        win.set_hit_map(_alpha(image))
        win.push(_bgra(image))

    def busy(self, now: float) -> bool:
        """要不要把帧率提上去：只有录音的金圈每走一步都要重画。"""
        return self._recording

    # ---------- 时间相关的小函数 ----------

    def _labels_top_in_buffer(self) -> int:
        """标签条在窗口里的上沿。**永远紧贴语音条上方**：朝上开时输入条先占顶部，
        标签就跟着条往下让一格，两者谁也不压谁。"""
        if self._orient == "up":
            return MARGIN + INPUT_STRIP_H + DRAWER_GAP
        return MARGIN

    def _bar_top_in_buffer(self) -> int:
        return self._labels_top_in_buffer() + TAG_TOP + (
            INPUT_STRIP_H + DRAWER_GAP if self._orient == "up" else 0
        )

    def _strip_top_in_buffer(self) -> int:
        """输入条在条窗口里的上沿：朝上开时在条上面，朝下开时在条下面。"""
        if self._orient == "up":
            return MARGIN
        return MARGIN + TAG_TOP + BAR_H + DRAWER_GAP

    # ---------- 打字框那扇小窗 ----------

    def _place_input(self) -> None:
        """把输入框摆到输入条留出的那一格上（屏幕坐标）。"""
        win = self._win
        line = self._input
        if win is None or line is None or not self._open:
            return
        fx, fy, _fw, _fh = input_field()
        line.place(win.x + MARGIN + fx, win.y + self._strip_top_in_buffer() + fy)

    # ---------- 命令候选窗 ----------

    def _on_text(self, text: str) -> None:
        """边打边过滤：首字符是 `/` 才出候选，打完空格或没匹配就收起。"""
        from . import commands

        body = text.strip()
        items = commands.match(body[1:]) if body[:1] in ("/", "／") else []
        if not items:
            self._cmd_items = []
            self._cmd_index = -1
            self._close_popup()
            return
        typed = body[1:].strip()
        if items != self._cmd_items:
            self._cmd_items = items       # 换了一份候选，刚才选到第几条就不作数了
        # 打了前缀、只剩一条时直接选中它：打了 `/重` 就不用再按方向键，回车即走。
        # **光打一个斜杠不算**——那时回车该什么也不做，不然命令只剩一条的情况下，
        # `/` + 回车就等于"把当前这份忘掉"，正是这条守卫要拦的事。
        self._cmd_index = 0 if (len(items) == 1 and typed) else -1
        self._ensure_popup()
        self._place_popup()

    def _on_key(self, key: int) -> bool:
        """输入框里的按键先过这里：候选窗开着时上下选、回车执行、Esc 关列表。"""
        if not self._cmd_items:
            return False
        if key in (VK_UP, VK_DOWN):
            step = -1 if key == VK_UP else 1
            if self._cmd_index < 0:
                self._cmd_index = len(self._cmd_items) - 1 if step < 0 else 0
            else:
                self._cmd_index = (self._cmd_index + step) % len(self._cmd_items)
            if self._popup is not None:
                self._popup.select(self._cmd_index)
            return True
        if key == VK_RETURN:
            if self._cmd_index < 0:
                return True       # 还没选：这一下归列表，什么都不执行
            self._pick_command(self._cmd_index)
            return True
        if key == VK_ESCAPE:
            self._cmd_items = []
            self._cmd_index = -1
            self._close_popup()
            return True
        return False

    def _popup_selected(self, index: int) -> None:
        """系统列表报"点中了第几行"：写回 `_cmd_index`。

        条每帧都跟着桌宠重摆一次，`_place_popup` 会按 `_cmd_index` 重设列表选中。
        不把鼠标选中的行写回来，松手前那一帧就把选中拨回旧值——点哪行都白点。
        """
        self._cmd_index = index

    def _pick_command(self, index: int) -> None:
        """选中一条命令：回填成 `/重来` 再走原来的提交路，不另开执行通道。"""
        if not 0 <= index < len(self._cmd_items):
            return
        name = self._cmd_items[index]
        self._cmd_items = []
        self._cmd_index = -1
        self._close_popup()
        if self._input is not None:
            self._input.set_text("/" + name)
            self._input.submit()
            # 鼠标点候选行时键盘焦点会跟着鼠标跑到列表上；收起后要把它还给
            # 输入框，否则老师接着打字一个字都进不去。
            self._input.focus()

    def _ensure_popup(self) -> Any:
        if self._popup is None:
            from .command_popup import CommandPopup

            self._popup = CommandPopup()
            self._popup.on_pick = self._pick_command
            self._popup.on_select = self._popup_selected
        return self._popup

    def _place_popup(self) -> None:
        """候选窗贴着输入框：往下开就在输入框下面，往上开就在上面。

        不往胶囊那边弹——压住正在滚的那行字，看着像把状态条吞了。
        """
        popup = self._popup
        if popup is None or not self._cmd_items:
            return
        win = self._win
        if win is not None:
            height = popup.height_for(len(self._cmd_items))
            fx, fy, fw, fh = input_field()
            input_top = win.y + self._strip_top_in_buffer() + fy
            below = input_top + fh + POPUP_GAP
            above = input_top - height - POPUP_GAP
            # 按输入框所在那块屏算上下空间：副屏上拿主屏的下沿判断，候选窗会
            # 判成"下面放得下"然后掉到屏幕外（D5）
            area_top, area_bottom = work_area_at(win.x + MARGIN + fx, input_top)[1::2]
            room_below = below + height <= area_bottom
            # 桌宠站在屏幕最下面时条也贴着底：候选窗照原方向摆会掉出屏幕，
            # 老师看不见就打不开。哪边放得下就往哪边翻。
            y = (below if room_below else above) if self._orient == "down" \
                else (above if above >= area_top else below)
            popup.move(win.x + MARGIN + fx, y, fw, len(self._cmd_items))
        popup.show(self._cmd_items, self._cmd_index)

    def _close_popup(self) -> None:
        if self._popup is not None:
            self._popup.hide()

    def _accept_text(self, text: str) -> bool | None:
        self._cmd_items = []
        self._cmd_index = -1
        self._close_popup()
        if self.on_submit:
            return self.on_submit(text)
        return None

    def _escape(self) -> None:
        if self._open:
            self.toggle(time.monotonic())

    def _show_input(self) -> None:
        win = self._win
        line = self._input
        if win is None or line is None:
            return
        if not self._previous:
            self._previous = self._foreground or foreground_window()
        self._place_input()
        line.show()
        line.focus()

    def _hide_input(self) -> None:
        line = self._input
        if line is None:
            return
        self._typing = False
        self._cmd_items = []
        self._cmd_index = -1
        self._close_popup()
        # 键盘还在我们这儿时才还；人已经点到别的程序去了，就别把前台拽回来
        ours = foreground_window() == line.hwnd
        line.hide()
        previous, self._previous = self._previous, 0
        if ours and previous:
            give_back_focus(previous)

    def _input_focused(self) -> None:
        """键盘进了输入框：那圈边亮成金色（金＝它在响应，和话筒录音同一套语言）。"""
        if self._typing:
            return
        self._typing = True
        self.tick(time.monotonic())

    def _input_blurred(self) -> None:
        if not self._typing:
            return
        self._typing = False
        self.tick(time.monotonic())

    def _arrow_angle_now(self, now: float) -> float:
        """箭头原地转：折叠朝下、展开朝上，只动角度不动位置。"""
        # 折叠时朝下（"往下还有东西"），展开时朝上（"点我收起来"）
        target = 180.0 if self._open else 0.0
        self._arrow_angle = target
        return target

    def _pulse(self, now: float) -> float:
        if not self._recording:
            return 0.0
        phase = ((now - self._pulse_t) % PULSE_S) / PULSE_S
        return round(phase, 2)

    # ---------- 那一行字 ----------

    def _line(self, now: float) -> tuple[str, str]:
        """这一刻该显示什么、什么颜色。优先级见模块开头。"""
        if self._notice and now < self._notice_until:
            return self._notice, "honey"
        # 判断的是"提示还在不在显示"，不是"有没有被提示过"：`_notice` 这个字段
        # 过了 4 秒也不会清空，按"非空"判等于第一次提示之后 hint 永远不出现。
        if self._hint:
            return self._hint, "gold"
        spoken = self._speech.current(now) if self._state == "speaking" else ""
        if spoken:
            return spoken, "ink"
        holding = self._speech.holding(now)
        if holding:
            return holding, "ink"
        if self._state == "listening":
            return "正在听…", "ink"
        if self._state == "thinking":
            return "我想想…", "gold"
        return self._base

    def _blink_hidden(self, now: float) -> bool:
        """交还页码前闪两下：不是装饰，是让老师知道"这行要变回页码了"。"""
        left = self._speech.hold_until - now
        if not self._speech.hold or left > BLINK_S or left <= 0:
            return False
        return int((BLINK_S - left) / (BLINK_S / 4)) % 2 == 1

    def _on_wheel(self, delta: int) -> None:
        """条上滚轮：翻没念完的那段全文。只在这段字占着条时有用。"""
        speech = self._speech
        if not speech.answer_visible():
            return
        now = time.monotonic()
        # 滚轮向上＝往回看，向下＝往后看；只看方向，一格固定挪一段
        speech.answer_scroll += -ANSWER_WHEEL_PX if delta > 0 else ANSWER_WHEEL_PX
        # 手在滚就是还在看：把让位时间往后推，别读到一半跳回页码
        speech.hold_until = max(speech.hold_until, now + 5.0)
        self._key = None
        self.tick(now)

    def _marquee_offset(self, text: str, now: float) -> int:
        """一句话比条还长：先停一下让人看清开头，再慢慢挪到结尾。"""
        if not text:
            return 0
        if self._speech.answer_visible() and text == self._speech.answer_text():
            return self._answer_offset(text)
        width = font(TEXT_PX).getlength(text)
        if width <= TEXT_W:
            self._marquee_text = text
            return 0
        if text != self._marquee_text:
            self._marquee_text = text
            self._marquee_t0 = now
        span = width - TEXT_W + 8
        elapsed = max(0.0, now - self._marquee_t0 - 1.0)
        return int(min(span, elapsed * SCROLL_SPEED))

    def _answer_offset(self, text: str) -> int:
        """没念完的全文字：先停在 ▶ 那儿，没念的部分就在眼前；滚轮前后挪。"""
        speech = self._speech
        span = max(0, int(font(TEXT_PX).getlength(text)) - TEXT_W)
        if not speech.spoken_until:
            return max(0, min(span, speech.answer_scroll))   # 一个字都没听到：从头看
        base = int(font(TEXT_PX).getlength(speech.full[: speech.spoken_until] + " ▶ ")) - 8
        return max(0, min(span, base + speech.answer_scroll))

    # ---------- 绘制 ----------

    def render(self, now: float) -> Image.Image:
        """整帧。可以脱离窗口调用——测试和出图走的就是这条路。"""
        image = self._background(self._open, self._recording).copy()
        if self._open:
            image.alpha_composite(self._strip_content(), (MARGIN, self._strip_top_in_buffer()))
        image.alpha_composite(self._tags_content(), (MARGIN, self._labels_top_in_buffer()))
        image.alpha_composite(self._bar_content(now), (MARGIN, self._bar_top_in_buffer()))
        return image

    def _background(self, is_open: bool, recording: bool) -> Image.Image:
        key = (is_open, recording, self._orient)
        if key == self._bg_key and self._bg is not None:
            return self._bg
        canvas = aa.Canvas((WIN_W, WIN_H))
        top = self._bar_top_in_buffer()
        # 一层很淡的投影：让胶囊在亮课件上也"浮"着，不糊成一块深色补丁
        shadow = _drop_shadow((WIN_W, WIN_H), (MARGIN, top, MARGIN + BAR_W - 1,
                                               top + BAR_H - 1), RADIUS, dy=3,
                              blur=6, alpha=70)
        canvas.rounded_rectangle(
            [MARGIN, top, MARGIN + BAR_W - 1, top + BAR_H - 1],
            radius=RADIUS, fill=BG, outline=LINE, width=1,
        )
        # 内描边：比外框再亮一点、退一圈，像光从上面擦过胶囊的上沿。
        # 整圈都画（只差分毫），比自己做顶部渐变省事，也不会在 PPT 亮背景上发灰。
        canvas.rounded_rectangle(
            [MARGIN + 1, top + 1, MARGIN + BAR_W - 2, top + BAR_H - 2],
            radius=RADIUS - 1, outline=(255, 244, 225, 18), width=1,
        )
        # 话筒圆：录音时是金的（"它在动"），平时是奶白的
        cx = MARGIN + MIC_L + MIC_D / 2
        cy = top + BAR_H / 2
        r = MIC_D / 2
        canvas.ellipse([cx - r, cy - r, cx + r, cy + r], fill=GOLD if recording else INK)
        image = shadow                        # 阴影垫在最底下，不能盖在胶囊上
        image.alpha_composite(canvas.finish())
        self._bg_key, self._bg = key, image
        return image

    def _bar_content(self, now: float) -> Image.Image:
        layer = Image.new("RGBA", (BAR_W, BAR_H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        top = 0

        # 话筒图标：胶囊 + 半圆 + 柄
        cx = MIC_L + MIC_D / 2
        cy = top + BAR_H / 2
        _mic_icon(draw, cx, cy, DARK)
        if self._hover == "mic" and not self._recording:
            # 划过话筒给一圈淡金：这条上平时只有箭头会回应，话筒看着像死的
            ring = aa.Canvas((BAR_W, BAR_H))
            r = MIC_D / 2 + 2.0
            ring.ellipse([cx - r, cy - r, cx + r, cy + r],
                         outline=(*GOLD[:3], 130), width=1)
            layer.alpha_composite(ring.finish())

        # 箭头：原地旋转，位置不动（热区在 _hit 里放宽到 56px）
        ax = BAR_W - ARROW_R - ARROW_D / 2
        ay = top + BAR_H / 2
        self._arrow(draw, ax, ay, hot=self._hover == "arrow",
                    down=self._pressed == "arrow")

        # 那一行字
        text, tone = self._line(now)
        alpha = 60 if self._blink_hidden(now) else 255
        offset = self._marquee_offset(text, now)
        self._paint_line(layer, text, tone, offset, alpha)

        # 录音的金圈：从话筒边向外扩、同时淡出
        if self._recording:
            phase = self._pulse(now)
            # 圈从话筒边缘往外扩一点点就够：条只有 42 高，扩太开会被条的边切掉
            ring_r = MIC_D / 2 + 2.0 + 2.6 * phase
            ring_a = int(225 * (1 - phase))
            ring = aa.Canvas((BAR_W, BAR_H))
            ring.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
                         outline=(*GOLD[:3], ring_a), width=2)
            layer.alpha_composite(ring.finish())
        return layer

    def _paint_line(self, layer: Image.Image, text: str, tone: str,
                    offset: int, alpha: int) -> None:
        """把那一行字画上去。

        常态那行把课件名写成奶黄、页码写灰：一眼先认是哪份课件，再看第几页。
        这是千问 `.idle b` 那条——只两色，不算破坏"一条上最多一个彩色元素"。
        """
        f = font(TEXT_PX)
        y = (BAR_H - (f.size + 8)) // 2
        color = (*TONE.get(tone, INK)[:3], alpha)
        if tone == "dim" and offset == 0 and " · " in text:
            head, _, rest = text.partition(" · ")
            head_w = int(f.getlength(head))
            if head_w + 8 < TEXT_W:
                layer.alpha_composite(
                    _clip_text(head, f, (*HONEY[:3], alpha), head_w + 2), (TEXT_L, y))
                layer.alpha_composite(
                    _clip_text(" · " + rest, f, color, TEXT_W - head_w - 2),
                    (TEXT_L + head_w, y))
                return
        piece = _clip_text(text, f, color, TEXT_W, offset)
        _fade_edges(piece, left=offset > 0,
                    right=f.getlength(text) - offset > TEXT_W)
        layer.alpha_composite(piece, (TEXT_L, y))

    # ---------- 文件标签条 ----------

    def set_tags(self, row: Any) -> None:
        """有人算出这一行该显示什么（`tags.row`）就交进来画。

        一样的行不重画：条每帧都跟着桌宠重摆，白重画会闪。
        """
        if self._tags is not None and self._tags.key() == row.key():
            return
        self._tags = row
        self._tag_boxes_key = None
        self._hide_tip()
        self._tip_at = 0.0

    def _visible(self) -> tuple[list[tuple[int, Any]], int]:
        """放得下的前几枚 + 还有几份没显示。

        宽度是**量**出来的（字体 `getlength`），不是按字数估的：三枚满 5 字
        的标签加起来 276px，比条本身还宽 4px，直接画会被窗口裁掉半个字。
        放不下就让最后那枚退进「+N」——半个标签比不显示更难看。

        两趟：先看全放得下几枚；放不下时得给「+N」自己留位置，再量一遍。
        """
        row = self._tags
        if row is None:
            return [], 0
        if not row.tags:
            return [], row.hidden
        f = font(TAG_PX)
        widths = [
            TAG_PAD * 2 + int(f.getlength(tag.label)) + TAG_CROSS for tag in row.tags
        ]
        limit = MARGIN + BAR_W

        def pack(room: int) -> int:
            """room：这一排还得额外让出的宽度（「+N」占的那一格）。"""
            x = MARGIN
            count = 0
            for width in widths:
                if x + width + room > limit:
                    break
                x += width + TAG_SPACE
                count += 1
            return count

        count = pack(0)
        hidden = row.hidden + len(row.tags) - count
        if hidden:
            # 「+N」自己也要占地方；位数一变宽度就变，所以量两趟就收敛
            for _ in range(2):
                room = TAG_SPACE + TAG_PAD * 2 + int(f.getlength(f"+{hidden}"))
                count = pack(room)
                hidden = row.hidden + len(row.tags) - count
        return list(enumerate(row.tags))[:count], hidden

    def _tag_layout(self) -> list[tuple[str, tuple[int, int, int, int]]]:
        """每个可点区域的（控件名, 窗口坐标矩形）。

        画和命中共用这一份——点得到的地方和看得见的地方才不会错位。
        错号排在前面：它是标签右端的一小块，两个框重叠时让它赢。
        """
        row = self._tags
        if row is None or not (row.tags or row.hidden):
            return []
        cache = (row.key(), self._orient)
        if self._tag_boxes_key == cache:
            return self._tag_boxes
        f = font(TAG_PX)
        top = self._labels_top_in_buffer()
        pills: list[tuple[str, tuple[int, int, int, int]]] = []
        crosses: list[tuple[str, tuple[int, int, int, int]]] = []
        shown, hidden = self._visible()
        x = MARGIN
        for index, tag in shown:
            width = TAG_PAD * 2 + int(f.getlength(tag.label)) + TAG_CROSS
            pills.append((f"tag{index}", (x, top, width, TAG_H)))
            crosses.append(
                (f"tagx{index}", (x + width - TAG_CROSS - 1, top + 4, TAG_CROSS, TAG_H - 8))
            )
            x += width + TAG_SPACE
        if hidden > 0:
            text = f"+{hidden}"
            width = TAG_PAD * 2 + int(f.getlength(text))
            pills.append(("tagmore", (x, top, width, TAG_H)))
        self._tag_boxes = crosses + pills
        self._tag_boxes_key = cache
        return self._tag_boxes

    def _tags_content(self) -> Image.Image:
        """那一行的像素。整块透明底：没有标签时一个字都不画。"""
        row = self._tags
        layer = Image.new("RGBA", (BAR_W, TAG_H), (0, 0, 0, 0))
        if row is None:
            return layer
        boxes = {key: rect for key, rect in self._tag_layout()}
        f = font(TAG_PX)
        _shown, hidden = self._visible()
        for index, tag in enumerate(row.tags):
            rect = boxes.get(f"tag{index}")
            if rect is None:
                continue
            x, _y, width, _h = rect
            hot = self._hover in (f"tag{index}", f"tagx{index}")
            self._paint_pill(
                layer, f, x - MARGIN, width, tag.label,
                color=HONEY if tag.is_deck else DIM,
                highlighted=tag.is_deck, hot=hot,
                reserve=TAG_CROSS, cross=hot,
            )
        if hidden > 0:
            rect = boxes.get("tagmore")
            if rect is not None:
                x, _y, width, _h = rect
                self._paint_pill(
                    layer, f, x - MARGIN, width, f"+{hidden}", color=DIM,
                    highlighted=False, hot=self._hover == "tagmore",
                )
        return layer

    def _paint_pill(
        self, layer: Image.Image, f, left: int, width: int, text: str,
        *, color: tuple, highlighted: bool, hot: bool,
        reserve: int = 0, cross: bool = False,
    ) -> None:
        """一枚标签：圆角胶囊 + 几个字（当前课件那枚亮一档，其余灰一档）。"""
        canvas = aa.Canvas((BAR_W, TAG_H))
        # 深底不是为了好看：标签条浮在角色和课件之间，背后可能是白底 PPT。
        # 浅底浅字在白课件上等于没字，跟胶囊用玄毛底是同一个理由。
        fill = (*BG[:3], 228) if highlighted else (*BG[:3], 206)
        edge = (*HONEY[:3], 112) if highlighted else (255, 244, 225, 34)
        if hot:
            edge = (*GOLD[:3], 168)
        canvas.rounded_rectangle(
            [left + 0.5, 0.5, left + width - 0.5, TAG_H - 0.5],
            radius=TAG_H / 2, fill=fill, outline=edge, width=1,
        )
        layer.alpha_composite(canvas.finish())
        room = width - TAG_PAD * 2 - reserve
        piece = _clip_text(text, f, (*color[:3], 255), room)
        layer.alpha_composite(piece, (left + TAG_PAD, (TAG_H - (f.size + 4)) // 2))
        if cross:
            mark = _clip_text("×", f, (*DIM[:3], 230), TAG_CROSS)
            layer.alpha_composite(
                mark, (left + width - TAG_CROSS, (TAG_H - (f.size + 4)) // 2)
            )

    # ---------- 悬停气泡：全名放不下，就单独开一扇小窗 ----------

    def _hover_tick(self, now: float) -> None:
        """鼠标贴着某个标签满 0.4 秒才弹气泡，离开就收。

        划过去不算：老师从屏幕这头划到那头，一路弹气泡比不弹更烦。
        """
        tag = self._hover if _is_tag(self._hover) else ""
        if not tag:
            self._tip_at = 0.0
            self._hide_tip()
            return
        if not self._tip_at:
            self._tip_at = now
            return
        if now - self._tip_at < TAG_HOVER_S:
            return
        text = self._tip_label(tag)
        if text and text != self._tip_text:
            self._show_tip(text, tag)

    def _tip_label(self, control: str) -> str:
        """气泡里写什么：标签给全名，计数那个给一句人话。"""
        row = self._tags
        if row is None:
            return ""
        if control == "tagmore":
            return f"还有 {row.hidden} 份，点开看全单"
        index = _index_of(control)
        if 0 <= index < len(row.tags):
            return row.tags[index].full
        return ""

    def _show_tip(self, text: str, control: str) -> None:
        """气泡贴在标签上方；贴到屏幕上边缘就翻到下方。窗口本身不变宽。"""
        win = self._win
        rect = next(
            (box for key, box in self._tag_layout()
             if key == control or key == control.replace("tagx", "tag")),
            None,
        )
        if win is None or rect is None:
            return
        f = font(TAG_TIP_PX)
        width = min(TAG_TIP_MAX, int(f.getlength(text)) + TAG_TIP_PAD * 2)
        height = f.size + TAG_TIP_PAD * 2
        line = _clip_text(text, f, (*INK[:3], 255), width - TAG_TIP_PAD * 2)

        canvas = aa.Canvas((width, height))
        canvas.rounded_rectangle(
            [0.5, 0.5, width - 0.5, height - 0.5],
            radius=6, fill=(24, 18, 12, 246), outline=(*HONEY[:3], 60), width=1,
        )
        image = canvas.finish()
        image.alpha_composite(line, (TAG_TIP_PAD, TAG_TIP_PAD // 2 + 1))

        # 标签提示跟着标签所在那块屏走：副屏在主屏左边/上方时，按主屏原点夹
        # 会把气泡扯回主屏，看着像"提示跑到别人屏幕上去了"（D5）
        area_left, area_top, area_right, area_bottom = work_area_at(
            win.x + rect[0], win.y + rect[1]
        )
        x = win.x + rect[0]
        above = win.y + rect[1] - height - 4
        y = above if above >= area_top + 8 else win.y + rect[1] + TAG_H + 4
        x = max(area_left + 8, min(x, area_right - width - 8))
        y = max(area_top + 8, min(y, area_bottom - height - 8))

        tip = self._tip
        if tip is None:
            tip = LayeredWindow(width, height, x, y, "tagtip", quit_on_destroy=False)
            self._tip = tip
        else:
            tip.resize(width, height)
            tip.move(x, y)
        tip.push(_bgra(image))
        tip.raise_topmost()
        self._tip_text = text

    def _hide_tip(self) -> None:
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None
        self._tip_text = ""

    def _strip_content(self) -> Image.Image:
        """输入条：一枚药丸输入框（原生 EDIT 盖在里芯上），2026-11-01 起左边没有「+」了。

        输入框的底色由 EDIT 自己刷（它是不透明的），所以这里能"露出来"的只有
        里芯外的那一圈：1px 亮边＋四角的抗锯齿。键盘进来时那圈边换金色。
        """
        layer = Image.new("RGBA", (BAR_W, INPUT_STRIP_H), (0, 0, 0, 0))
        fx, fy, fw, fh = input_field()
        layer.alpha_composite(_drop_shadow(
            (BAR_W, INPUT_STRIP_H), (fx - 1, fy - 1, fx + fw, fy + fh),
            fh // 2 + 1, dy=2, blur=4, alpha=55))
        canvas = aa.Canvas((BAR_W, INPUT_STRIP_H))
        rim = (*HONEY[:3], 110) if self._typing else LINE
        canvas.rounded_rectangle(
            [fx - 1, fy - 1, fx + fw, fy + fh], radius=fh // 2 + 1,
            fill=FIELD_RIM, outline=rim, width=1,
        )
        # 里芯：EDIT 的窗口按同一个半径裁圆，这一层只负责四角的抗锯齿
        canvas.rounded_rectangle(
            [fx, fy, fx + fw - 1, fy + fh - 1], radius=fh // 2, fill=FIELD,
        )
        layer.alpha_composite(canvas.finish())
        return layer

    def _arrow(self, draw: ImageDraw.ImageDraw, cx: float, cy: float,
               hot: bool = False, down: bool = False) -> None:
        """一个 10px 的小箭头，绕自己的中心转，位置一个像素都不动。"""
        angle = math.radians(self._arrow_angle)
        cos, sin = math.cos(angle), math.sin(angle)
        points = []
        for px, py in ((-4.5, -2.0), (0.0, 2.4), (4.5, -2.0)):
            points.append((cx + px * cos - py * sin, cy + px * sin + py * cos))
        # 按下变金：这条上金＝"它正在响应"，和录音时话筒变金是同一套语言
        fill = GOLD if down else (INK if hot else DIM)
        draw.line(points, fill=fill, width=2, joint="curve")

    # ---------- 命中 ----------

    def _hit(self, x: int, y: int) -> str:
        """窗口坐标 → 控件名。标签条 + 胶囊三块 + 打开时的输入条。"""
        labels_top = self._labels_top_in_buffer()
        if labels_top <= y < labels_top + TAG_H:
            # 错号排在布局前面，所以它先赢：它就在标签右端那一小块里
            for key, (bx, by, bw, bh) in self._tag_layout():
                if bx <= x < bx + bw and by <= y < by + bh:
                    return key
        bar_top = self._bar_top_in_buffer()
        if self._open:
            strip_top = self._strip_top_in_buffer()
            if (MARGIN <= x < MARGIN + BAR_W
                    and strip_top <= y < strip_top + INPUT_STRIP_H):
                return "strip"
        if MARGIN <= x < MARGIN + BAR_W and bar_top <= y < bar_top + BAR_H:
            if x < MARGIN + MIC_L + MIC_D:
                return "mic"
            # 箭头：视觉只有 22px，热区放到 56px，并吃掉右边的留白
            if x >= MARGIN + BAR_W - 56:
                return "arrow"
            return "text"
        return ""

    def _on_click(self, x: int, y: int) -> None:
        control = self._hit(x, y)
        self._pressed = control
        self._dragging = False
        # 拖动阈值在按下这一下就定好：拖动过程中不再问系统 DPI，
        # 而且"这一下是哪块屏"按按下时算才准——条被拖过两块屏时 DPI 并不跟着变。
        self._press_at = cursor_pos() if control in ("text", "arrow", "mic") else None
        self._slop_px = self._slop()
        # 拉开时点到哪都该能接着打字：这一下点击就是抢前台的许可，
        # 直接把键盘交给打字框；条自己从头到尾都不当前台。
        if self._open and self._input is not None:
            self._input.focus()
        if control == "mic":
            self._mic_down = True
            self._pulse_t = time.monotonic()   # 金圈从按下这一刻开始脉冲
            if self.on_press:
                self.on_press()
        # 按下就重画一下：按钮"按进去了"要当场看得见，不是松手后才突然发生
        self.tick(time.monotonic())

    def _on_move(self, x: int, y: int) -> None:
        if self._mic_down:
            return
        if self._press_at is None:
            # 没按着就是在划过：只更新高亮，别做别的（光标由 `_on_cursor` 管）
            hover = self._hit(x, y)
            if hover != self._hover:
                self._hover = hover
                self.tick(time.monotonic())
            return
        mx, my = cursor_pos()
        dx = mx - self._press_at[0]
        dy = my - self._press_at[1]
        if not self._dragging and math.hypot(dx, dy) < self._slop_px:
            return
        self._dragging = True
        if self.on_drag:
            self.on_drag(dx, dy)

    def _slop(self) -> float:
        """判定"点击还是拖动"的阈值，按显示缩放折成物理像素。

        条本身不做 DPI 缩放（260px 在哪块屏上都是 260px），150% 的笔记本上它看着
        就比别处小；这时候手抖的实际像素更少，还按 4px 判会先到阈值——
        想点一下，结果把桌宠拖走了。阈值跟着缩放走，手感才和 100% 屏一致。
        """
        win = self._win
        return CLICK_SLOP * (window_scale(win.hwnd) if win is not None else 1.0)

    def _tag_click(self, control: str) -> None:
        """点标签＝设成课件；点错号＝从这一课去掉；点「+N」＝看全单。

        删完不留撤销（2026-11-01 共识）：错号本来就只有鼠标贴近才出现，
        误触概率低，真删错了重新拖一次也就两秒。
        """
        row = self._tags
        if row is None:
            return
        self._hide_tip()
        if control == "tagmore":
            if self.on_more:
                self.on_more()
            return
        index = _index_of(control)
        if not 0 <= index < len(row.tags):
            return
        tag = row.tags[index]
        if control.startswith("tagx"):
            if self.on_untag:
                self.on_untag(tag.path)
        elif self.on_tag:
            self.on_tag(tag.path)

    def _set_pointer(self) -> None:
        """按此刻的落点定光标。**不做缓存**：缓存的话，光标从别的窗口移回来时
        我们还以为"上次已经设过手型了"，于是不设，屏幕上就留着别的窗口的形状。
        `SetCursor` 设成同一个值是几微秒的事，值不了这个坑。"""
        set_pointer(self._hover in POINTER_CONTROLS or _is_tag(self._hover))

    def _on_cursor(self, x: int, y: int) -> None:
        """系统来问光标形状：按这一刻的落点答。拖拽中不换，免得箭头一路闪。"""
        if self._press_at is not None:
            return
        hover = self._hit(x, y)
        if hover != self._hover:
            self._hover = hover
            self.tick(time.monotonic())     # 划过就亮，不等下一帧轮询
        self._set_pointer()

    def _on_release(self, _x: int, _y: int) -> None:
        """松手：**按按下时落的那一格结账，不看落点**。

        以前按松手位置重算命中，于是"在发送圆上按下、手歪两像素松手"会落进空白，
        表现成点了没反应；反过来在空白处按下、拖到按钮上松手又会误触发。
        按钮这种东西，认的是按下，不是松开——和系统按钮、网页按钮一个道理。
        """
        if self._mic_down:
            self._mic_down = False
            self._pressed = ""          # 这一笔到此为止，别留给下一次松手
            self.tick(time.monotonic())  # 松手立刻弹回，不留按下态
            if self.on_release:
                self.on_release()
            self._press_at = None
            return
        control, self._pressed = self._pressed, ""
        moved, self._dragging = self._dragging, False
        self._press_at = None
        self.tick(time.monotonic())
        if moved:
            if self.on_drag_done:
                self.on_drag_done()
            return
        if _is_tag(control):
            self._tag_click(control)
            return
        if control in ("text", "arrow") and self.on_toggle:
            # 那行字和箭头都是开合热区：想回看的人会先戳字，不必先找小箭头
            self.on_toggle()

    def _on_capture_lost(self) -> None:
        """鼠标被别的窗口抢走：按住的话得松手，不然麦一直开着。"""
        self._mic_down = False
        self._dragging = False
        self._press_at = None
        self._pressed = ""          # 这一下作废，别留到下一次松手去结账
        if self.on_release and self._recording:
            self.on_release()

    # ---------- 外部改设置 ----------

    def toggle(self, now: float | None = None) -> None:
        """开＝显示输入条；关＝收起它。条本身不长高。"""
        self._open = not self._open
        if self._open:
            self._show_input()
        else:
            self._hide_input()

    def set_recording(self, on: bool, now: float | None = None) -> None:
        if on and not self._recording:
            self._pulse_t = time.monotonic() if now is None else now
        self._recording = on

    def menu_anchor(self) -> tuple[int, int] | None:
        """菜单从哪儿弹：输入条左端那一点。没拉开/没窗口时没有锚点。"""
        win = self._win
        if not self._open or win is None:
            return None
        return (
            win.x + MARGIN + DRAWER_PAD + 15,
            win.y + self._strip_top_in_buffer() + INPUT_STRIP_H // 2,
        )

    @property
    def open(self) -> bool:
        return self._open

    @property
    def hwnd(self) -> int | None:
        """条窗口的句柄。给它挂 OLE 拖放要用（它压在角色脚下，会挡住那一块）。"""
        return self._win.hwnd if self._win is not None else None


def _mic_icon(draw: ImageDraw.ImageDraw, cx: float, cy: float, color: tuple) -> None:
    """话筒：一根胶囊、一段半圆、一截柄。

    比例按"头大、托小"来：胶囊是主角，托只要够宽过它就行。反过来画，
    14px 下会变成一个"人"字——谁看都不像话筒。
    """
    draw.rounded_rectangle([cx - 2.4, cy - 7.2, cx + 2.4, cy + 0.6], radius=2.4, fill=color)
    arc = []
    for step in range(17):
        deg = math.pi * (0.10 + 0.80 * step / 16)
        arc.append((cx - 3.4 * math.cos(deg), cy + 0.6 + 3.4 * math.sin(deg)))
    draw.line(arc, fill=color, width=2, joint="curve")
    draw.line([(cx, cy + 3.4), (cx, cy + 7.0)], fill=color, width=2)


def _drop_shadow(size: tuple[int, int], box: tuple[float, float, float, float],
                 radius: float, *, dy: float, blur: float, alpha: int) -> Image.Image:
    """一层很淡的投影：条在亮课件上不至于糊成一块深色补丁。

    MARGIN 留的 12px 就是给它和抗锯齿用的；`dy + blur*2` 不超过这个数就不会被
    窗口边切平。只画在缓存的那几帧上，滚动字幕时不会逐帧再算。
    """
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    x0, y0, x1, y1 = box
    ImageDraw.Draw(layer).rounded_rectangle(
        [x0, y0 + dy, x1, y1 + dy], radius=radius, fill=(0, 0, 0, alpha))
    return layer.filter(ImageFilter.GaussianBlur(blur))


def _fade_edges(layer: Image.Image, *, left: bool, right: bool, span: int = 14) -> None:
    """两头各做一个渐隐，免得字被"一刀切"。

    中文没有词间空格，硬切在屏幕上就是半截字；渐隐让人一眼看出"后面还有"，
    也顺手把滚动时从哪边进出说清楚了。
    """
    if not (left or right) or layer.width <= span * 2:
        return
    alpha = np.asarray(layer, dtype=np.uint8)[:, :, 3].astype(np.float32)
    ramp = np.linspace(0.0, 1.0, span)
    if right:
        alpha[:, -span:] *= ramp
    if left:
        alpha[:, :span] *= ramp[::-1]
    array = np.array(layer, dtype=np.uint8)
    array[:, :, 3] = alpha.astype(np.uint8)
    layer.paste(Image.fromarray(array))


def _clip_text(text: str, f, color: tuple, width: int, offset: int = 0) -> Image.Image:
    """把一行字裁成 width 宽：超宽时按 offset 横向挪，用来做句内滚动。"""
    layer = Image.new("RGBA", (max(1, width), f.size + 8), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((-offset, 0), text, font=f, fill=color)
    return layer


def _index_of(control: str) -> int:
    """`tag2` / `tagx2` → 2。标签的控件名里就带着它是第几个。"""
    digits = "".join(char for char in control if char.isdigit())
    return int(digits) if digits else -1


def _is_tag(control: str) -> bool:
    """这一格是不是标签条上的（标签本体 / 错号 / 计数）。"""
    return control.startswith("tag")


def _alpha(image: Image.Image):
    return np.asarray(image, dtype=np.uint8)[:, :, 3].copy()


def _bgra(image: Image.Image):
    array = np.asarray(image.convert("RGBA"), dtype=np.float32)
    alpha = array[:, :, 3:4] / 255.0
    array[:, :, :3] *= alpha
    return array.astype(np.uint8)[:, :, [2, 1, 0, 3]]
