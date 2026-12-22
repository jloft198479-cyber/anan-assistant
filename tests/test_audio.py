from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from digital_human.audio import AudioPlayer, envelope


def test_envelope_returns_bounded_levels() -> None:
    samples = np.linspace(-32768, 32767, 24000, dtype=np.int16)
    levels = envelope(samples.tobytes(), 24000, frame_ms=40)
    assert len(levels) == 25
    assert all(0.0 <= value <= 1.0 for value in levels)
    assert max(levels) == 1.0


def test_envelope_handles_silence() -> None:
    levels = envelope(bytes(4800), 24000, frame_ms=40)
    assert levels == [0.0] * 3


# 下面这几项守的是用户报过的「说完了，但是它的嘴还一直在动」：播放器播空之后必须报
# audio_idle，语音层才敢把状态切回 idle。改 audio.py 的回调或定时器前先跑这几项。

CHUNK = np.full(480, 1000, dtype=np.int16).tobytes()
SAMPLE_RATE = 24000


class _FakeStream:
    """替掉 sd.OutputStream：测试不该开真扬声器，更不该出声。"""

    def start(self) -> None:
        pass

    def abort(self) -> None:
        pass

    def close(self) -> None:
        pass


class _Recorder:
    def __init__(self) -> None:
        self.types: list[str] = []
        self.events: list[dict] = []
        self.idle = threading.Event()

    def __call__(self, event: dict) -> None:
        self.types.append(event["type"])
        self.events.append(event)
        if event["type"] == "audio_idle":
            self.idle.set()


def _no_hardware(self: AudioPlayer) -> None:
    if self._stream is None:
        self._stream = _FakeStream()


@pytest.fixture
def player(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(AudioPlayer, "_ensure_stream_locked", _no_hardware)
    recorder = _Recorder()
    audio = AudioPlayer(SAMPLE_RATE, recorder)
    yield audio, recorder
    audio.close()


def _wait_levels(recorder: _Recorder, count: int, timeout: float = 1.0) -> list[dict]:
    """音量/事件现在由通知线程发：等它送到，不抢跑读。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        levels = [event for event in recorder.events if event["type"] == "audio_level"]
        if len(levels) >= count:
            return levels
        time.sleep(0.01)
    return [event for event in recorder.events if event["type"] == "audio_level"]


def _play(player: AudioPlayer, frames: int = 480) -> None:
    """顶替声卡回调，把队列里的声音取走。"""
    player._callback(np.zeros((frames, 1), dtype=np.int16), frames, None, None)


def test_is_idle_follows_the_queue(player: tuple[AudioPlayer, _Recorder]) -> None:
    audio, _ = player
    assert audio.is_idle()
    audio.enqueue(CHUNK)
    assert not audio.is_idle()
    _play(audio)
    assert audio.is_idle()


def test_audio_idle_arrives_after_drain(player: tuple[AudioPlayer, _Recorder]) -> None:
    audio, recorder = player
    audio.enqueue(CHUNK)
    _play(audio)
    assert recorder.idle.wait(1.0), "播空后必须报 audio_idle，否则桌宠永远卡在「正在说」"
    assert "audio_start" in recorder.types


def test_pause_between_chunks_does_not_close(player: tuple[AudioPlayer, _Recorder]) -> None:
    """句子之间的小停顿不算说完：0.25 秒内又来一块，就不能提前收口。"""
    audio, recorder = player
    audio.enqueue(CHUNK)
    _play(audio)
    audio.enqueue(CHUNK)
    _play(audio)
    assert recorder.idle.wait(1.0)
    assert recorder.types.count("audio_idle") == 1
    assert recorder.types.count("audio_start") == 2


def test_audio_level_tracks_the_samples_sent_to_speaker(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    """嘴型跟着真正播出去的声音走：有声音就报出高电平，不是没数。"""
    audio, recorder = player
    audio.level_interval_s = 0
    audio.enqueue(np.full(480, 8000, dtype=np.int16).tobytes())
    _play(audio)
    levels = [event["value"] for event in _wait_levels(recorder, 1)]
    assert levels and levels[0] > 0.3


def test_audio_level_keeps_syllable_peaks(player: tuple[AudioPlayer, _Recorder]) -> None:
    """守「嘴只张十几次、看起来不像说话」：连续几块偏轻、突然一块重，
    重的那块必须明显高出来，否则整句会被糊成一次张嘴。"""
    audio, recorder = player
    audio.level_interval_s = 0
    quiet = np.full(480, 300, dtype=np.int16).tobytes()
    loud = np.full(480, 9000, dtype=np.int16).tobytes()
    for chunk in (quiet, quiet, quiet, loud):
        audio.enqueue(chunk)
        _play(audio)
    levels = [event["value"] for event in _wait_levels(recorder, 4)]
    assert len(levels) == 4
    assert min(levels) < 0.35 <= max(levels)



def test_audio_level_is_zero_when_nothing_is_playing(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    audio, recorder = player
    audio.level_interval_s = 0
    _play(audio)
    levels = [event["value"] for event in _wait_levels(recorder, 1)]
    assert levels and levels[0] == 0.0


def test_audio_level_reports_absolute_loudness_too(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    """同一条事件要带绝对响度：口型分档看它，不能只看"比平均响多少"这个比值。"""
    audio, recorder = player
    audio.level_interval_s = 0
    audio.enqueue(np.full(480, 8000, dtype=np.int16).tobytes())
    _play(audio)
    levels = _wait_levels(recorder, 1)
    assert levels
    rms = levels[0]["rms"]
    assert 0.2 < rms < 0.3          # 8000/32768 ≈ 0.244
    assert levels[0]["value"] > 0.3


def test_stop_clears_queue_without_idle(player: tuple[AudioPlayer, _Recorder]) -> None:
    """打断走的是 audio_stop，不是 audio_idle，两者不能混。"""
    audio, recorder = player
    audio.enqueue(CHUNK)
    audio.stop()
    assert audio.is_idle()
    assert "audio_stop" in recorder.types
    assert "audio_idle" not in recorder.types


def test_a_dead_speaker_is_reported_once_and_the_rest_of_the_turn_is_dropped(monkeypatch) -> None:
    """扬声器打不开：一句话、一次。不能每块声音弹一次、20 块弹 20 次（审查问题 18）。"""
    import sounddevice as sd

    def no_speaker(**_kwargs):
        raise sd.PortAudioError("No output device")

    monkeypatch.setattr(sd, "OutputStream", no_speaker)
    rec = _Recorder()
    player = AudioPlayer(SAMPLE_RATE, rec)
    pcm = b"\x00\x01" * 480
    for _ in range(20):
        player.enqueue(pcm)
    errors = [e for e in rec.events if e["type"] == "audio_error"]
    assert len(errors) == 1
    assert player.is_idle(), "打不开扬声器后，剩下的声音还在排队"

    # 下一轮再试一次：不把上一轮的失败当成永久
    player.stop()
    player.enqueue(pcm)
    assert len([e for e in rec.events if e["type"] == "audio_error"]) == 2
    player.close()


def test_callback_only_moves_data_and_events_come_from_the_notifier(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    """PortAudio 规矩：声卡回调里只搬数据——不能发事件、不能现开线程。

    以前一播声音就在回调里开 `threading.Timer`（复现时 1 分钟近千条线程），
    并在回调线程里直接调 on_event。现在事件统一由 `audio-notify` 线程发。
    """
    audio, _recorder = player
    seen: list[tuple[str, str]] = []
    audio.on_event = lambda event: seen.append(
        (threading.current_thread().name, str(event.get("type")))
    )
    audio.enqueue(CHUNK)
    threads_before = threading.active_count()
    callback_thread = threading.Thread(
        target=_play, args=(audio,), name="fake-portaudio-callback"
    )
    callback_thread.start()
    callback_thread.join()
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and not any(name == "audio-notify" for name, _ in seen):
        time.sleep(0.01)
    assert seen, "通知线程没把事件送出来"
    assert all(name == "audio-notify" for name, _ in seen), seen
    assert threading.active_count() <= threads_before, "回调这一次不该新开线程"


def test_stream_reopens_after_idle_close(monkeypatch: pytest.MonkeyPatch) -> None:
    """闲置后把声卡流关掉，再来声音要能重新开流、照常播完收口。"""
    monkeypatch.setattr(AudioPlayer, "_ensure_stream_locked", _no_hardware)
    rec = _Recorder()
    audio = AudioPlayer(SAMPLE_RATE, rec, idle_close_s=0.05)
    try:
        audio.enqueue(CHUNK)
        _play(audio)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and audio._stream is not None:
            time.sleep(0.01)
        assert audio._stream is None, "闲置后没关流"

        audio.enqueue(CHUNK)
        _play(audio)
        assert audio._stream is not None, "再来声音没重新开流"
        assert rec.idle.wait(1.0), "重新开流后播空没报 audio_idle"
        assert rec.types.count("audio_start") == 2
    finally:
        audio.close()


def test_enqueue_drops_half_a_sample_instead_of_blowing_up(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    """半个采样（奇数字节）不能让 int16 解析抛错、这一轮后面的声音全丢（审核 P1-2）。"""
    audio, _recorder = player
    audio.enqueue(b"\x00\x01" * 480 + b"\x02")      # 961 字节：多出半个采样
    assert not audio.is_idle(), "奇数字节直接抛了，没排上"


def test_enqueue_of_a_single_byte_is_ignored(
    player: tuple[AudioPlayer, _Recorder],
) -> None:
    """只有一个字节：截掉半个采样后什么都不剩，当作没声音，不抛错。"""
    audio, _recorder = player
    audio.enqueue(b"\x01")
    assert audio.is_idle()
