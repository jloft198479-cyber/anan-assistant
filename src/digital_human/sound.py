"""状态音：办完事给一声。短、轻、能关。

为什么是代码合成，不是下载素材：
- 音效是版权作品，不是代码。"开源音效库"这个东西不存在——sounddevice、
  pygame 那类只是播放器，里面一个音效都没有；
- 系统自带音效（C:\\Windows\\Media）不能随软件分发；
- 合成的好处是能调：音高、时长、衰减都写在参数里，换形象就能换音色。

哪些地方出声、哪些不出：
- 只出"办完事的回执"（收下、备好、没听清、出错、收工）；
- 一律不出"语气音"（笑声、叹气）——教室里几十次必腻，还会和语音打架；
- 说话时一律不播；音量压得低，且能一键关。
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

RATE = 22050          # 单声道 22.05kHz：够用，一个音几 KB
LEVEL = 0.22          # 峰值占满幅度的比例。教室里听得见，不炸耳朵
FADE_TAIL_S = 0.005   # 收口淡出，否则尾巴会"咔"一声

# base 基频（Hz）、dur 时长（秒）、harmonics 泛音配比、decay 衰减快慢、sweep 音高滑向 base*sweep
RECIPES: dict[str, dict] = {
    # 收下课件：一记干脆的木质"嗒"
    "take": {"base": 880.0, "dur": 0.11, "harmonics": (1.0, 0.35, 0.12), "decay": 28.0, "sweep": 0.92},
    # 备课好了：亮一点、长一点，"叮"
    "ready": {"base": 660.0, "dur": 0.18, "harmonics": (1.0, 0.5, 0.18), "decay": 15.0, "sweep": 1.0},
    # 收工：往下走一点，像"那今天就到这儿"
    "bye": {"base": 520.0, "dur": 0.26, "harmonics": (1.0, 0.4, 0.2), "decay": 9.0, "sweep": 0.82},
    # 没听清：往上挑，疑问感
    "confused": {"base": 400.0, "dur": 0.18, "harmonics": (1.0, 0.25), "decay": 12.0, "sweep": 1.45},
    # 出错：低、闷，不刺耳也不欢快
    "sorry": {"base": 300.0, "dur": 0.22, "harmonics": (1.0, 0.3), "decay": 11.0, "sweep": 0.78},
}


def synth(name: str, rate: int = RATE) -> np.ndarray:
    """合成一个音，返回 float32 波形（±1 之内）。名字不认识就报错，别静默。"""
    spec = RECIPES[name]
    count = max(1, int(spec["dur"] * rate))
    t = np.arange(count, dtype=np.float64) / rate
    # 音高随时间指数滑动：落地感来自这里，纯定频听着像门铃坏了
    freq = spec["base"] * spec["sweep"] ** (t / spec["dur"])
    phase = 2.0 * np.pi * np.cumsum(freq) / rate
    wave_ = np.zeros(count, dtype=np.float64)
    for order, amp in enumerate(spec["harmonics"], start=1):
        wave_ += amp * np.sin(phase * order)
    # 泛音是叠加上去的，不归一化峰值会超过 1；按配比总和缩回去，音色不变
    wave_ /= sum(spec["harmonics"])
    env = np.exp(-spec["decay"] * t)
    attack = max(1, int(0.004 * rate))     # 起手 4ms，太陡会"啪"一声
    env[:attack] *= np.linspace(0.0, 1.0, attack)
    tail = min(count, max(1, int(FADE_TAIL_S * rate)))
    env[-tail:] *= np.linspace(1.0, 0.0, tail)
    return (wave_ * env).astype(np.float32)


def pcm(name: str, rate: int = RATE) -> np.ndarray:
    """归一化到固定响度的 16bit 单声道采样。"""
    wave_ = synth(name, rate)
    peak = float(np.max(np.abs(wave_))) or 1.0
    return (wave_ / peak * LEVEL * 32767.0).astype(np.int16)


def write_wav(path: Path, name: str, rate: int = RATE) -> None:
    """写成一个 WAV，供形象包自带（用户想换音色就走这条路）。"""
    data = pcm(name, rate)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as fp:
        fp.setnchannels(1)
        fp.setsampwidth(2)
        fp.setframerate(rate)
        fp.writeframes(data.tobytes())


def read_wav(path: Path, rate: int = RATE) -> np.ndarray | None:
    """读用户自带的 WAV，顺手统一采样率。读不动就返回 None（宁可没声，别崩）。"""
    try:
        with wave.open(str(path), "rb") as fp:
            channels, width, src_rate = fp.getnchannels(), fp.getsampwidth(), fp.getframerate()
            raw = fp.readframes(fp.getnframes())
    except (OSError, EOFError, wave.Error):
        return None
    if width != 2 or channels < 1:
        return None
    data = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1).astype(np.int16)
    if src_rate != rate and data.size:
        # 线性重采样：状态音只有几十毫秒，这点误差听不出来
        count = max(1, int(data.size * rate / src_rate))
        idx = np.linspace(0, data.size - 1, count)
        data = np.interp(idx, np.arange(data.size), data.astype(np.float64)).astype(np.int16)
    return data


class SoundKit:
    """一个形象包对应一套状态音。包里没有 `sounds/<名字>.wav` 就用合成的那版。"""

    def __init__(self, pack_dir: Path | None, *, enabled: bool = True) -> None:
        self._dir = (pack_dir / "sounds") if pack_dir is not None else None
        self.enabled = enabled
        self._cache: dict[str, np.ndarray] = {}

    def samples(self, name: str) -> np.ndarray | None:
        if name in self._cache:
            return self._cache[name]
        if name not in RECIPES:
            return None
        data = None
        if self._dir is not None:
            path = self._dir / f"{name}.wav"
            if path.exists():
                data = read_wav(path)
        if data is None:
            data = pcm(name)
        self._cache[name] = data
        return data

    def play(self, name: str, *, quiet: bool = False) -> None:
        """出个声。`quiet=True` 时不播（比如它正在说话）。

        出任何岔子都咽下去：没声卡、设备被占、包里的 wav 坏了，
        都不该让一堂课崩在"叮"这一声上。
        """
        if not self.enabled or quiet:
            return
        data = self.samples(name)
        if data is None:
            return
        try:
            import sounddevice as sd

            sd.play(data, RATE)
        except Exception as exc:  # noqa: BLE001 - 没声卡/被占用/驱动异常，一律不该影响上课
            from .config import log

            log(f"状态音没播出来 {type(exc).__name__}: {exc}")
