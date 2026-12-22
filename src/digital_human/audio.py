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
        self._drained = True
        self._counter = 0
        # 通知线程：声卡回调里只记「该报什么、什么时候播空」，事件和定时全由
        # 这条普通线程做（声卡回调的规矩：回调里只搬数据，不能建线程、发事件）。
        self._wake = threading.Event()
        self._closed = False
        self._announces: deque[tuple[str, list[float], int]] = deque()
        self._pending_levels: deque[tuple[float, float]] = deque(maxlen=64)
        self._empty_since: float | None = None
        self._recent: deque[float] = deque(maxlen=LEVEL_WINDOW)
        self._last_level_at = 0.0
        self._played = 0
        # 扬声器打不开后这一轮不再重试、不再报：每块声音各弹一次「扬声器打不开」，
        # 20 块就弹 20 次（审查问题 18）。stop() 时清掉，下一轮再试一次。
        self._broken = False
        # 事件次序：通知线程撒出去的事件和 stop() 的 audio_stop 都要先过这把锁，
        # 并用 _epoch 作废「stop 之前攒下的旧通知」，避免旧一轮的 audio_start
        # 排在 audio_stop 后面把桌宠又点亮成「正在说」。
        self._emit_lock = threading.RLock()
        self._epoch = 0
        self._stream_gen = 0
        self._notifier = threading.Thread(
            target=self._notify_loop, name="audio-notify", daemon=True
        )
        self._notifier.start()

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
            self._queue.append((identifier, samples.copy(), levels))
            self._drained = False
            self._empty_since = None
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
            self._drained = True
            self._played = 0
            self._recent.clear()
            self._broken = False                   # 新一轮：给扬声器一次机会
            self._announces.clear()
            self._pending_levels.clear()
            self._empty_since = None
            self._epoch += 1                       # 作废还没撒出去的旧通知
            stream = self._stream
            self._stream = None
        _close_stream(stream)
        self._wake.set()
        if had_audio:
            with self._emit_lock:
                self.on_event({"type": "audio_stop"})

    def close(self) -> None:
        self.stop()
        self._closed = True
        self._wake.set()
        notifier, self._notifier = self._notifier, None
        if notifier is not None and notifier is not threading.current_thread():
            notifier.join(timeout=0.5)

    def _ensure_stream_locked(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream_gen += 1
            gen = self._stream_gen

            # 每一条流带自己的代号：闲置关流还没关干净时又开了新流，
            # 旧流的回调看到代号变了就只填零、不再抢队列里的声音。
            def callback(outdata, frames, time_info, status, _gen: int = gen) -> None:
                self._callback(outdata, frames, time_info, status, gen=_gen)

            stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=480,
                callback=callback,
            )
            stream.start()
            self._stream = stream
        except (sd.PortAudioError, OSError, ValueError) as exc:
            self._stream = None
            self.on_event({"type": "audio_error", "message": f"扬声器打不开：{exc}"})

    def _callback(self, outdata, frames, time_info, status, gen: int | None = None) -> None:
        """声卡回调：只搬数据，顺手记下「该报什么」。

        不建线程、不发事件、不等别的东西——这是声卡回调的硬规矩
        （回调跑在实时高优先级线程，抢锁、建线程会把声卡缓冲和界面一起卡住）。
        要发的事件放到 `_announces` / `_pending_levels`，由通知线程去发。
        """
        del time_info, status
        out = outdata.reshape(-1)
        if gen is not None and gen != self._stream_gen:
            out[:] = 0
            return
        filled = 0
        with self._lock:
            while filled < frames:
                if self._current is None:
                    if not self._queue:
                        break
                    self._current = self._queue.popleft()
                    self._offset = 0
                    self._announce_locked(self._current)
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
                if self._empty_since is None:
                    self._empty_since = time.monotonic()
            else:
                self._empty_since = None
        if filled < frames:
            out[filled:] = 0
        level = self._track_level(out)
        if level is not None:
            self._pending_levels.append(level)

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


    def _announce_locked(self, item: tuple[str, np.ndarray, list[float]]) -> None:
        """回调里只记账，不调 on_event（发事件由通知线程做）。"""
        identifier, samples, levels = item
        duration_ms = round(samples.size / self.sample_rate * 1000)
        self._announces.append((identifier, levels, duration_ms))

    def _notify_loop(self) -> None:
        """普通线程：把回调攒下的通知发出去，并管「播完」与闲置关流。

        替代了以前在回调里现开 `threading.Timer` 的做法——一秒钟几十个定时器
        线程会抢执行权、把界面也拖慢。
        """
        drain_delay_s = 0.25
        while not self._closed:
            self._wake.wait(0.02)
            self._wake.clear()
            announces: list[tuple[str, list[float], int]] = []
            pending_levels: list[tuple[float, float]] = []
            idle: dict[str, Any] | None = None
            stream: sd.OutputStream | None = None
            with self._lock:
                epoch = self._epoch
                if self._announces:
                    announces = list(self._announces)
                    self._announces.clear()
                if self._pending_levels:
                    pending_levels = list(self._pending_levels)
                    self._pending_levels.clear()
                if self._empty_since is not None:
                    if self._current is None and not self._queue:
                        gap = time.monotonic() - self._empty_since
                        if not self._drained and gap >= drain_delay_s:
                            self._drained = True
                            played_s = round(self._played / self.sample_rate, 1)
                            idle = {"type": "audio_idle", "played_s": played_s}
                        if self._stream is not None and gap >= self.idle_close_s:
                            stream = self._stream
                            self._stream = None
                    else:
                        self._empty_since = None
            if announces or pending_levels or idle is not None:
                with self._emit_lock:
                    if epoch == self._epoch:
                        for identifier, chunk_levels, duration_ms in announces:
                            self.on_event(
                                {
                                    "type": "audio_start",
                                    "chunk_id": identifier,
                                    "levels": chunk_levels,
                                    "duration_ms": duration_ms,
                                }
                            )
                        for value, rms in pending_levels:
                            self.on_event(
                                {"type": "audio_level", "value": value, "rms": rms}
                            )
                        if idle is not None:
                            self.on_event(idle)
            if stream is not None:
                _close_stream(stream)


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
