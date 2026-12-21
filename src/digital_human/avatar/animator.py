"""表情调度：把「现在是什么状态」翻成「显示哪一帧、往上浮几像素、身体歪几度」。

调度都在这里，桌宠窗口只负责把给到的帧贴上去。

三件事：
- **嘴**：说话时三档（闭 / 半开 / 大张）。**开合跟相对电平**（跟得上 4 字/秒的音节），
  **开多大跟绝对响度**——按本段回答自己的响度中位数折算，音量滑杆怎么调都不影响档位比例。
- **身**：绕底部中点缓慢摆重心（7–9 秒一轮），说话时叠一点跟着语流的摆动。
  角度**量化到 0.2°**，缓存才命中——不量化就是每帧重转一次，白烧 CPU。
- **眼**：眨眼间隔取对数正态（人眼不是等间隔眨），说话中只在真停顿（响度归零）眨。

另外有一个「说话中临时换整图」的覆盖状态：只给有语义的时机用（语气脸、打招呼、收工那类），
`_flash` 在说话中走它——`_flash` 的常规路径只让 idle/listening 用，说话中会被忽略。
不再按固定节奏插播抬手：整图没有抬起的中间帧，手会"瞬移"，看着荒谬（2026-10-30 定的）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .pack import AvatarPack

BREATH_PERIOD_S = 3.2
BREATH_PIXELS = 1.6
BLINK_HOLD_S = 0.13

# 重心摆动：故意和呼吸错开频率（同频像机器在抖）
SWAY_PERIOD_S = 8.0
SWAY_DEG = 0.7
# 语流摆动：说话时叠上去，幅度跟着响度走
FLOW_PERIOD_S = 1.9
FLOW_DEG = 0.25
FLOW_TAU_S = 1.0          # 响度低通，免得身体跟着每个音节抖
MAX_DEG = 0.9             # 总角上限：再大 2× 缩放会贴边
ANGLE_STEP = 0.2          # 角度量化步长（度）

# 嘴的两件事分开定：
# - **开合**跟相对电平（`audio.py` 的 `value`）：40ms 一块跟最近半秒比，跟得上 4 字/秒的音节。
#   为什么不拿绝对响度开合：字与字之间本来就有 40–100ms 的近静音（实测 18 秒里 43 处），
#   按响度会不停触发"合嘴"，而合嘴是立刻生效的 → 每个字缝都变成一次闭嘴，嘴基本张不开
#   （2026-10-30 真机反馈"说话时嘴一直闭着"，就是这么来的）。
# - **开多大**跟绝对响度：等于本段中位数的落在"半开"，比中位数响 15% 以上才大张。
MOUTH_ON = 0.35
MOUTH_OFF = 0.18
MOUTH_HOLD_S = 0.05       # 和 2026-10-24 那版一致：约等于一帧，跟得上 4 字/秒
MOUTH_WIDE = 1.15         # 大张门槛 = 本段响度中位数 × 1.15
WIDE_TAU_S = 0.12         # 分档用的响度低通：不滤一下会在半开/大张之间来回跳
RMS_WINDOW = 240          # 响度样本窗口（60ms 一帧，约 14 秒）
RMS_FLOOR = 0.012         # 和 audio.py 的静音线一致：算中位数时把静音剔掉，
                          # 不然停顿会把中位数压低，一半的帧都变成"大张"（实测踩过）
RMS_MIN_SAMPLES = 8       # 有这么多块有声样本才认中位数（约 0.5 秒），否则先按"半开"走

# 眨眼
BLINK_MEDIAN_S = 3.2
BLINK_SIGMA = 0.5
BLINK_MIN_S = 1.2
BLINK_MAX_S = 9.0


@dataclass(frozen=True)
class Pose:
    state: str
    index: int
    dy: int
    angle: float = 0.0      # 正数 = 向右倾（顺时针），单位度，已按 ANGLE_STEP 量化


class AvatarAnimator:
    def __init__(self, pack: AvatarPack, rng: random.Random | None = None) -> None:
        self._pack = pack
        self._rng = rng or random.Random()
        self._state = ""
        self._blink = False
        self._mouth = False
        self._tier = "m"
        self._talk = False
        self._mouth_at = 0.0
        self._next_talk = 0.0
        self._next_blink = 0.0
        self._blink_until = 0.0
        self._rms_hist: list[float] = []
        self._rms_ref = 0.0
        self._rms_ref_at = 0.0
        self._last_rms: float | None = None
        self._wide = 0.0
        self._wide_at: float | None = None
        self._flow = 0.0
        self._last_now = 0.0
        self._override = ""
        self._override_until = 0.0

    # ---------- 对外 ----------

    def override(self, name: str, now: float, hold: float) -> None:
        """说话中临时换一张整图（语气脸、打招呼、收工这类有语义的时机）。包里没这张就不认。"""
        if name not in self._pack.states:
            return
        self._override = name
        self._override_until = now + hold

    def quiet(self) -> bool:
        """这会儿是不是真停顿（响度落到静音线以下）——眨眼拿它当门槛。"""
        return self._last_rms is not None and self._last_rms < RMS_FLOOR

    def pose(self, state: str, now: float, level: float | None = None,
             rms: float | None = None) -> Pose:
        if state != self._state:
            self._state = state
            self._blink = False
            self._mouth = False
            self._tier = "m"
            self._talk = False
            self._mouth_at = now - MOUTH_HOLD_S
            self._next_talk = now
            self._next_blink = now + self._blink_gap()
            self._rms_hist.clear()
            self._rms_ref = 0.0
            self._last_rms = None
            self._wide = 0.0
            self._wide_at = None
            self._flow = 0.0
            self._override = ""
            self._override_until = 0.0

        name, frames = self._pack.group(state)
        if name == "speaking":
            self._follow_voice(now, level, rms)
        else:
            self._mouth = False
            self._tier = "m"

        # 覆盖：说话中临时换一张整图，嘴定格在那一张（已知代价，§3 边界）
        if self._override and now < self._override_until:
            over, _ = self._pack.group(self._override)
            self._last_now = now
            return Pose(over, 0, self._breath(now), self._sway(now, None))

        if self._pack.states.get("blink"):
            self._tick_blink(now, self._can_blink(name))
        else:
            self._blink = False

        angle = self._sway(now, rms)
        self._last_now = now

        if self._blink:
            return Pose("blink", 0, self._breath(now), angle)
        return Pose(name, self._mouth_index(name, frames),
                    self._breath(now) - (1 if self._mouth else 0), angle)

    # ---------- 嘴 ----------

    def _follow_voice(self, now: float, level: float | None, rms: float | None) -> None:
        if rms is not None:
            self._track_rms(rms, now)

        if level is None:
            # 没有音量数据：按帧率轮转"开-合"，看着像在说
            if now >= self._next_talk:
                self._talk = not self._talk
                self._next_talk = now + 1.0 / max(self._pack.talk_fps, 1.0)
            self._tier = "a" if self._talk else "m"
            self._mouth = self._talk
            return

        # 开合：跟音节电平（两根阈值 + 50ms 锁，2026-10-24 验过的节奏）
        if now - self._mouth_at >= MOUTH_HOLD_S:
            if level >= MOUTH_ON and not self._mouth:
                self._mouth = True
                self._mouth_at = now
            elif level <= MOUTH_OFF and self._mouth:
                self._mouth = False
                self._mouth_at = now

        # 开多大：半开/大张跟本段响度中位数比。这里不设闸——开合已经决定"说没说字"，
        # 再给分档加一道"稳住才切"的闸，目标在 e/a 之间跳时计时会被反复清零，
        # 结果是嘴迟迟张不开（2026-10-30 的坑）。低通一下就够稳了。
        if not self._mouth:
            self._tier = "m"
        elif self._rms_ref > 0.0 and self._wide >= MOUTH_WIDE * self._rms_ref:
            self._tier = "a"
        else:
            self._tier = "e"

    def _track_rms(self, rms: float, now: float) -> None:
        self._last_rms = rms
        self._rms_hist.append(rms)
        if len(self._rms_hist) > RMS_WINDOW:
            del self._rms_hist[0]
        if now - self._rms_ref_at >= 0.5 or self._rms_ref <= 0.0:
            voiced = sorted(x for x in self._rms_hist if x >= RMS_FLOOR)
            # 样本太少时别拿第一个数当锚：一开始 ref 偏小，一段话开头会连着"大张"。
            self._rms_ref = voiced[len(voiced) // 2] if len(voiced) >= RMS_MIN_SAMPLES else 0.0
            self._rms_ref_at = now
        # 分档用的响度：一阶低通 120ms，别跟音节抖
        if self._wide_at is None:
            self._wide = rms
        else:
            k = min(1.0, max(0.0, now - self._wide_at) / WIDE_TAU_S)
            self._wide += (rms - self._wide) * k
        self._wide_at = now
        # 语流摆动用的响度：再慢一档（1 秒），别跟音节抖
        dt = max(0.0, min(0.2, now - self._last_now))
        self._flow += (rms - self._flow) * (dt / FLOW_TAU_S)

    def _mouth_index(self, name: str, frames: tuple) -> int:
        if name != "speaking":
            return 0
        index = self._pack.mouth.get(self._tier)
        if index is None:
            # 老包没写 mouth：退回"0 张开、1 张闭"
            index = 0 if self._mouth else min(1, len(frames) - 1)
        return max(0, min(len(frames) - 1, index))

    # ---------- 眼 ----------

    def _blink_gap(self) -> float:
        gap = self._rng.lognormvariate(math.log(BLINK_MEDIAN_S), BLINK_SIGMA)
        return min(BLINK_MAX_S, max(BLINK_MIN_S, gap))

    def _can_blink(self, name: str) -> bool:
        if name == "idle":
            return True
        # 说话中只在真停顿时眨：张着嘴眨眼会把嘴型带走 0.13 秒；
        # "闭嘴档"不能当停顿用——它占说话的大头，那样说话时会一直眨。
        return name == "speaking" and self.quiet()

    def _tick_blink(self, now: float, can_start: bool) -> None:
        """眨完才排下一次。**开始**要等真停顿，眨眼本身不因为又有声而中断——
        中断会变成"每帧重开"：一停一说就把一次眨眼切成好几次，看着像抽搐。"""
        if self._blink:
            if now >= self._blink_until:
                self._blink = False
                self._next_blink = now + self._blink_gap()
            return
        if now >= self._next_blink and can_start:
            self._blink = True
            self._blink_until = now + BLINK_HOLD_S

    # ---------- 身 ----------

    def _sway(self, now: float, rms: float | None) -> float:
        total = SWAY_DEG * math.sin(now * 2 * math.pi / SWAY_PERIOD_S)
        if rms is not None and self._state == "speaking" and self._rms_ref > 0:
            loud = min(1.0, self._flow / (1.2 * self._rms_ref))
            total += FLOW_DEG * loud * math.sin(now * 2 * math.pi / FLOW_PERIOD_S)
        total = max(-MAX_DEG, min(MAX_DEG, total))
        return round(total / ANGLE_STEP) * ANGLE_STEP

    @staticmethod
    def _breath(now: float) -> int:
        phase = math.sin(now * 2 * math.pi / BREATH_PERIOD_S)
        return round(-BREATH_PIXELS * (1 + phase) / 2)
