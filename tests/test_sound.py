"""状态音：合成、读写、开关。

这些音只在"办完事"的瞬间响一下，出错的表现是"该响没响"或者"响得像门铃坏了"。
所以这里的判据是波形本身：长度对得上、峰值不炸、每个音听感不同。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from digital_human import sound


def test_every_recipe_makes_a_short_clean_click() -> None:
    """时长按配方走，波形不爆、不出 NaN。"""
    for name, spec in sound.RECIPES.items():
        wave = sound.synth(name)
        assert wave.size == pytest.approx(spec["dur"] * sound.RATE, abs=2), name
        assert np.isfinite(wave).all(), name
        assert np.abs(wave).max() <= 1.0, name
        assert np.abs(wave).max() > 0.2, name       # 有声音，别是哑炮
        assert abs(float(wave[0])) < 0.02, name      # 起手不留"啪"的一声


def test_pcm_is_loud_enough_but_not_clipping() -> None:
    """统一响度：太轻课堂听不见，顶到满幅会破。"""
    for name in sound.RECIPES:
        data = sound.pcm(name)
        assert data.dtype == np.int16
        peak = int(np.abs(data.astype(np.int32)).max())
        assert peak == pytest.approx(sound.LEVEL * 32767, rel=0.02), name
        assert peak < 32767


def test_each_sound_is_told_apart() -> None:
    """五个音不能是同一个东西听个响：两两比较，波形得不一样。"""
    waves = {name: sound.synth(name) for name in sound.RECIPES}
    names = list(waves)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            x, y = waves[a], waves[b]
            n = min(x.size, y.size)
            assert np.abs(x[:n] - y[:n]).max() > 0.1, f"{a} 和 {b} 太像了"


def test_wav_round_trip_keeps_the_sound(tmp_path: Path) -> None:
    """用户自带 wav 走的是这条路：写出去再读回来，长度和幅度不许走样。"""
    path = tmp_path / "take.wav"
    sound.write_wav(path, "take")
    back = sound.read_wav(path)

    assert back is not None
    expect = sound.pcm("take")
    assert back.size == expect.size
    assert np.abs(back.astype(np.int32) - expect.astype(np.int32)).max() <= 1


def test_a_broken_wav_falls_back_silently(tmp_path: Path) -> None:
    """包里躺着一个坏文件，不能让它把上课拖崩，也不能假装有声音。"""
    bad = tmp_path / "take.wav"
    bad.write_bytes(b"not a wav at all")
    assert sound.read_wav(bad) is None


def test_pack_sound_overrides_the_synthesised_one(tmp_path: Path) -> None:
    """形象包里有同名 wav 就用它——这是用户换音色的入口。"""
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    mine = np.full(400, 8000, dtype=np.int16)
    import wave as wave_module

    with wave_module.open(str(sounds / "take.wav"), "wb") as fp:
        fp.setnchannels(1)
        fp.setsampwidth(2)
        fp.setframerate(sound.RATE)
        fp.writeframes(mine.tobytes())

    kit = sound.SoundKit(tmp_path)
    data = kit.samples("take")
    assert data is not None and data.size == 400
    # 包里没有的音，仍然退回合成，不是"缺一个就整包没声"
    assert kit.samples("bye") is not None


def test_switching_it_off_plays_nothing(monkeypatch) -> None:
    """一键关掉之后，一次都不许出声。"""
    calls: list[tuple] = []
    fake = type(sys)("sounddevice")
    fake.play = lambda data, rate: calls.append((data.size, rate))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake)

    off = sound.SoundKit(None, enabled=False)
    off.play("take")
    assert calls == []

    on = sound.SoundKit(None, enabled=True)
    on.play("take")
    assert len(calls) == 1

    # 它正在说话的那一下不插嘴
    on.play("take", quiet=True)
    assert len(calls) == 1


def test_unknown_name_is_a_no_op() -> None:
    """名字打错不该出声，也不该崩——宁可没声。"""
    kit = sound.SoundKit(None)
    assert kit.samples("没有这个音") is None
