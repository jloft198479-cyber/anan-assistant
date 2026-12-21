from __future__ import annotations

import contextlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import numpy as np
import sounddevice as sd

EventEmitter = Callable[[dict[str, Any]], None]

SILENCE_MIN_AMP = 100      # 绝对地板，免得把底噪当语音
LEVEL_FLOOR = 0.012        # 约 -38dBFS，低于它一律算静音
LEVEL_RATIO = 1.5          # 比「最近半秒的平均能量」高 50% 才算一个音节
LEVEL_WINDOW = 30          # 最近 600 毫秒（回调一块 20 毫秒，一秒 50 块）


def envelope(pcm: bytes, sample_rate: int, frame_ms: int = 40) -> list[float]:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return []
    frame = max(1, int(sample_rate * frame_ms / 1000))
    count = math.ceil(samples.size / frame)
    padded = np.zeros(count * frame, dtype=np.float32)
    padded[: samples.size] = samples
    frames = padded.reshape(count, frame) / 32768.0
    rms = np.sqrt(np.mean(frames**2, axis=1))
    peak = float(rms.max())
    if peak <= 1e-6:
        return [0.0] * count
    return [round(float(value), 3) for value in np.clip(rms / peak * 1.6, 0.0, 1.0)]


class AudioPlayer:
    def __init__(
        self,
        sample_rate: int,
        on_event: EventEmitter,
        *,
        idle_close_s: float = 0.6,
        level_interval_s: float = 0.04,
    ) -> None:
        self.sample_rate = sample_rate
        self.on_event = on_event
        self.idle_close_s = idle_close_s
        self.level_interval_s = level_interval_s
        self._lock = threading.Lock()
        self._queue: deque[tuple[str, np.ndarray, list[float]]] = deque()
        self._current: tuple[str, np.ndarray, list[float]] | None = None
        self._offset = 0
        self._stream: sd.OutputStream | None = None
        self._idle_timer: threading.Timer | None = None
        self._drain_timer: threading.Timer | None = None
        self._drained = True
        self._counter = 0
        self._recent: deque[float] = deque(maxlen=LEVEL_WINDOW)
        self._last_level_at = 0.0
        self._played = 0
        # 扬声器打不开后这一轮不再重试、不再报：每块声音各弹一次「扬声器打不开」，
        # 20 块就弹 20 次（审查问题 18）。stop() 时清掉，下一轮再试一次。
        self._broken = False

    def enqueue(self, pcm: bytes, chunk_id: str | None = None) -> None:
        # 半个采样（奇数字节）会让 int16 解析抛错、这一轮后面的声音全丢：
        # 截掉最后一个字节，播放器这层自己兜住，不指望上游每次都对齐。
        if len(pcm) % 2:
            pcm = pcm[:-1]
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size == 0:
            return
        self._counter += 1
        identifier = chunk_id or f"chunk-{self._counter}"
        levels = envelope(pcm, self.sample_rate)
        with self._lock:
            if self._broken:
                return                          # 这一轮已经没救了：别再排队、别再弹
            self._cancel_idle_locked()
            self._cancel_drain_locked()
            self._queue.append((identifier, samples.copy(), levels))
            self._drained = False
            self._ensure_stream_locked()
            if self._stream is None:
                # 刚才那次开流失败：这一轮剩下的声音全部作废，只留那一句提示
                self._broken = True
                self._queue.clear()

    def is_idle(self) -> bool:
        """当前没有待播的声音（还在播的也算“没播完”）。"""
        with self._lock:
            return self._current is None and not self._queue

    def stop(self) -> None:
        with self._lock:
            had_audio = self._stream is not None or self._current is not None or bool(self._queue)
            self._queue.clear()
            self._current = None
            self._offset = 0
            self._cancel_idle_locked()
            self._cancel_drain_locked()
            self._drained = True
            self._played = 0
            self._recent.clear()
            self._broken = False                   # 新一轮：给扬声器一次机会
            stream = self._stream
            self._stream = None
        _close_stream(stream)
        if had_audio:
            self.on_event({"type": "audio_stop"})

    def close(self) -> None:
        self.stop()

    def _ensure_stream_locked(self) -> None:
        if self._stream is not None:
            return
        try:
            stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=480,
                callback=self._callback,
            )
            stream.start()
            self._stream = stream
        except (sd.PortAudioError, OSError, ValueError) as exc:
            self._stream = None
            self.on_event({"type": "audio_error", "message": f"扬声器打不开：{exc}"})

    def _callback(self, outdata, frames, time_info, status) -> None:
        del time_info, status
        out = outdata.reshape(-1)
        filled = 0
        with self._lock:
            while filled < frames:
                if self._current is None:
                    if not self._queue:
                        break
                    self._current = self._queue.popleft()
                    self._offset = 0
                    self._announce(self._current)
                samples = self._current[1]
                take = min(frames - filled, samples.size - self._offset)
                out[filled : filled + take] = samples[self._offset : self._offset + take]
                self._offset += take
                filled += take
                self._played += take
                if self._offset >= samples.size:
                    self._current = None
                    self._offset = 0
            if self._current is None and not self._queue:
                self._schedule_idle_locked()
                self._schedule_drain_locked()
        if filled < frames:
            out[filled:] = 0
        level = self._track_level(out)
        if level is not None:
            value, rms = level
            self.on_event({"type": "audio_level", "value": value, "rms": rms})

    def _track_level(self, out: np.ndarray) -> tuple[float, float] | None:
        """拿真正送进声卡的那段样本算音量，返回（相对电平、绝对 RMS）。

        相对电平的判据是「这一块比最近半秒的平均能量高多少」，不是「这一块绝对有多响」。
        早先用的是快攻慢放包络除以固定值，结果只要还在说话就一直是高值，
        音节之间的起伏被抹平，19 秒里嘴只张了十几次。

        绝对 RMS 是给「分档」用的：相对电平再高也可能是小声，拿它张嘴就会
        「轻声也大张嘴」。RMS 会跟着 TTS 音量滑杆变，所以消费端要按本段中位数折算。
        """
        block = out.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(block**2))) if block.size else 0.0
        self._recent.append(rms)
        now = time.monotonic()
        if now - self._last_level_at < self.level_interval_s:
            return None
        self._last_level_at = now
        if rms < LEVEL_FLOOR:
            return 0.0, rms
        base = max(float(np.mean(self._recent)), LEVEL_FLOOR)
        return min(1.0, rms / (base * LEVEL_RATIO)), rms


    def _announce(self, item: tuple[str, np.ndarray, list[float]]) -> None:
        identifier, samples, levels = item
        duration_ms = round(samples.size / self.sample_rate * 1000)
        self.on_event(
            {
                "type": "audio_start",
                "chunk_id": identifier,
                "levels": levels,
                "duration_ms": duration_ms,
            }
        )

    def _schedule_idle_locked(self) -> None:
        if self._idle_timer is not None:
            return
        timer = threading.Timer(self.idle_close_s, self._idle_close)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _cancel_idle_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _idle_close(self) -> None:
        with self._lock:
            self._idle_timer = None
            if self._current is not None or self._queue:
                return
            stream = self._stream
            self._stream = None
        _close_stream(stream)

    def _schedule_drain_locked(self) -> None:
        """声音播空了，稍等一下再报“播完”，免得句子之间的小停顿被当成结束。"""
        if self._drain_timer is not None or self._drained:
            return
        timer = threading.Timer(0.25, self._announce_drained)
        timer.daemon = True
        self._drain_timer = timer
        timer.start()

    def _cancel_drain_locked(self) -> None:
        if self._drain_timer is not None:
            self._drain_timer.cancel()
            self._drain_timer = None

    def _announce_drained(self) -> None:
        with self._lock:
            self._drain_timer = None
            if self._current is not None or self._queue:
                return
            self._drained = True
            played_s = round(self._played / self.sample_rate, 1)
        self.on_event({"type": "audio_idle", "played_s": played_s})


class AudioRecorder:
    def __init__(
        self,
        sample_rate: int,
        on_level: Callable[[float], None] | None = None,
        *,
        on_audio: Callable[[bytes], None] | None = None,
        level_interval_s: float = 0.05,
    ) -> None:
        self.sample_rate = sample_rate
        self.on_level = on_level
        self.on_audio = on_audio
        self.level_interval_s = level_interval_s
        self._stream: sd.InputStream | None = None
        self._buffer = bytearray()
        self._last_level = 0.0

    def start(self) -> tuple[bool, str]:
        self.cancel()
        try:
            stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=480,
                callback=self._callback,
            )
            stream.start()
            self._stream = stream
        except (sd.PortAudioError, OSError, ValueError) as exc:
            self._stream = None
            return False, f"麦克风打不开：{exc}"
        return True, ""

    def _callback(self, indata, frames, time_info, status) -> None:
        del frames, time_info, status
        data = indata.tobytes()
        self._buffer.extend(data)
        if self.on_audio is not None:
            self.on_audio(data)
        now = time.monotonic()
        if self.on_level is not None and now - self._last_level >= self.level_interval_s:
            self._last_level = now
            level = float(np.abs(indata).max()) / 32768.0
            self.on_level(level)

    def stop(self) -> bytes:
        stream = self._stream
        self._stream = None
        _close_input(stream)
        data = bytes(self._buffer)
        self._buffer.clear()
        return data

    def cancel(self) -> None:
        stream = self._stream
        self._stream = None
        _close_input(stream)
        self._buffer.clear()

    def close(self) -> None:
        self.cancel()


def _close_stream(stream: sd.OutputStream | None) -> None:
    if stream is None:
        return
    with contextlib.suppress(Exception):
        stream.abort()
    with contextlib.suppress(Exception):
        stream.close()


def _close_input(stream: sd.InputStream | None) -> None:
    if stream is None:
        return
    with contextlib.suppress(Exception):
        stream.stop()
    with contextlib.suppress(Exception):
        stream.close()
