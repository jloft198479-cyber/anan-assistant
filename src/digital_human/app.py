from __future__ import annotations

import asyncio
import contextlib
import json
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from .audio import AudioPlayer, AudioRecorder
from .config import Settings
from .lesson import Lesson, page_text
from .orchestrator import Orchestrator
from .pdf import PdfRenderer
from .providers import build_embedder, build_providers


class App:
    def __init__(self, lesson: Lesson, settings: Settings, loop: asyncio.AbstractEventLoop) -> None:
        self.lesson = lesson
        self.settings = settings
        self.loop = loop
        self.window: Any = None
        self.page = 1
        self._backlog: list[str] = []
        self._turn: Future | None = None
        self._listen_queue: asyncio.Queue[bytes | None] | None = None
        self._listen_task: Future | None = None
        self._asr_failed = False
        self._renderer: PdfRenderer | None = None
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf")

        if lesson.pdf_path:
            self._renderer = PdfRenderer(lesson.pdf_path, width=1600)

        asr, llm, tts = build_providers(settings)
        embed = build_embedder(settings)
        self.player = AudioPlayer(settings.output_sample_rate, self._on_audio_event)
        self.recorder = AudioRecorder(
            settings.input_sample_rate,
            self._on_mic_level,
            on_audio=self._on_recorded_audio,
        )
        self.orchestrator = Orchestrator(
            lesson, settings, asr, llm, tts, self._push, embedder=embed.embedder
        )
        if embed.notice:
            self._push({"type": "notice", "message": embed.notice})
        # 坐标在后台算：算好之前提问自动只走按字那一路，算好了下一问就用上两路。
        # 失败的话 orchestrator.ask 会把降级那一句带出来，这里不用再管。
        asyncio.run_coroutine_threadsafe(self.orchestrator.retriever.prepare(), self.loop)

    # ---------- window bridge ----------

    def attach(self, window: Any) -> None:
        self.window = window
        pending, self._backlog = self._backlog, []
        for script in pending:
            self._evaluate(script)

    def close(self) -> None:
        self._closed = True
        listening = self._cancel_listen_stream()
        if listening is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                listening.result(timeout=1.5)
        if self._turn is not None:
            self._turn.cancel()
            self._turn = None
        self.player.close()
        self.recorder.close()
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = None
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _evaluate(self, script: str) -> None:
        window = self.window
        if window is None:
            if len(self._backlog) < 400:
                self._backlog.append(script)
            return
        try:
            window.evaluate_js(script)
        except Exception:
            if len(self._backlog) < 400:
                self._backlog.append(script)

    def _push(self, event: dict[str, Any]) -> None:
        if self._closed:
            return
        if event.get("type") == "audio":
            pcm = event.get("pcm")
            if pcm:
                self.player.enqueue(pcm)
            return
        payload = json.dumps(event, ensure_ascii=True, default=str)
        self._evaluate(f"window.dh && window.dh.onEvent({payload});")

    def _on_audio_event(self, event: dict[str, Any]) -> None:
        self.loop.call_soon_threadsafe(self._push, event)

    def _on_mic_level(self, level: float) -> None:
        self.loop.call_soon_threadsafe(self._push, {"type": "mic_level", "value": round(level, 3)})

    def _on_recorded_audio(self, data: bytes) -> None:
        queue = self._listen_queue
        if queue is None or self._closed:
            return
        self.loop.call_soon_threadsafe(queue.put_nowait, data)

    # ---------- API exposed to JS ----------

    def get_bootstrap(self) -> dict[str, Any]:
        return {
            "title": self.lesson.title,
            "page_count": self.lesson.page_count,
            "page": self.page,
            "lesson_id": self.lesson.lesson_id,
            "warnings": self.lesson.warnings,
            "sources": [source.get("name", "") for source in self.lesson.sources],
            "has_pdf": self._renderer is not None,
        }

    def get_page(self, index: int | None = None) -> dict[str, Any]:
        page = self._clamp(index if index is not None else self.page)
        return self._page_payload(page)

    def goto_page(self, index: int) -> dict[str, Any]:
        page = self._clamp(index)
        if page != self.page:
            self._cancel_turn(silent=True)
            self.page = page
        return self._page_payload(page)

    def next_page(self) -> dict[str, Any]:
        return self.goto_page(self.page + 1)

    def prev_page(self) -> dict[str, Any]:
        return self.goto_page(self.page - 1)

    def get_page_text(self, index: int) -> str:
        return page_text(self.lesson, self._clamp(index))

    def ask_text(self, text: str) -> dict[str, Any]:
        question = (text or "").strip()
        if not question:
            return {"ok": False, "message": "问题是空的"}
        self._begin_turn(question)
        return {"ok": True}

    def start_listening(self) -> dict[str, Any]:
        self._cancel_turn(silent=True)
        self._cancel_listen_stream()
        self.player.stop()
        ok, message = self.recorder.start()
        if not ok:
            self._push({"type": "error", "message": message})
            self._push({"type": "status", "state": "idle"})
            return {"ok": False, "message": message}
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._listen_queue = queue
        self._asr_failed = False
        self._listen_task = asyncio.run_coroutine_threadsafe(
            self._stream_listen(queue), self.loop
        )
        self._push({"type": "status", "state": "listening"})
        return {"ok": True, "message": ""}

    def stop_listening(self) -> dict[str, Any]:
        pcm = self.recorder.stop()
        minimum = int(self.settings.input_sample_rate * 2 * 0.25)
        if len(pcm) < minimum:
            self._cancel_listen_stream()
            self._push({"type": "status", "state": "idle"})
            self._push({"type": "notice", "message": "按住麦克风再说一次"})
            return {"ok": False}
        queue = self._listen_queue
        if self._asr_failed or queue is None:
            self._cancel_listen_stream()
            self._push({"type": "status", "state": "idle"})
            self._push({"type": "notice", "message": "语音识别没连上，按 T 打字提问"})
            return {"ok": False}
        self._listen_queue = None
        self._push({"type": "status", "state": "transcribing"})
        self.loop.call_soon_threadsafe(queue.put_nowait, None)
        return {"ok": True}

    def interrupt(self) -> dict[str, Any]:
        self.recorder.cancel()
        self._cancel_listen_stream()
        self._cancel_turn(silent=False)
        self._push({"type": "status", "state": "idle"})
        return {"ok": True}

    def toggle_fullscreen(self) -> dict[str, Any]:
        if self.window is not None:
            self.window.toggle_fullscreen()
        return {"ok": True}

    def quit_app(self) -> dict[str, Any]:
        if self.window is not None:
            self.window.destroy()
        return {"ok": True}

    # ---------- internals ----------

    def _clamp(self, index: int) -> int:
        try:
            value = int(index)
        except (TypeError, ValueError):
            value = self.page
        return max(1, min(self.lesson.page_count, value))

    def _page_payload(self, page: int) -> dict[str, Any]:
        image = ""
        if self._renderer is not None:
            try:
                image = self._renderer.data_url(page - 1)
            except Exception as exc:
                self._push({"type": "error", "message": f"这一页渲染失败：{exc}"})
        slide = next((item for item in self.lesson.slides if item.index == page), None)
        payload = {
            "page": page,
            "page_count": self.lesson.page_count,
            "title": slide.title if slide else "",
            "status": slide.status if slide else "",
            "image": image,
            "text": page_text(self.lesson, page),
        }
        self._prefetch(page + 1)
        return payload

    def _prefetch(self, page: int) -> None:
        if self._renderer is None or page < 1 or page > self.lesson.page_count:
            return
        renderer = self._renderer
        self._executor.submit(_safe_render, renderer, page - 1)

    def _begin_turn(self, question: str) -> None:
        self._cancel_turn(silent=True)
        self.player.stop()
        self._turn = asyncio.run_coroutine_threadsafe(
            self.orchestrator.ask(question, self.page), self.loop
        )

    def _cancel_turn(self, *, silent: bool) -> None:
        turn, self._turn = self._turn, None
        if turn is not None and not turn.done():
            turn.cancel()
        if not silent:
            self._push({"type": "interrupted"})

    def _cancel_listen_stream(self) -> Future | None:
        self._listen_queue = None
        task, self._listen_task = self._listen_task, None
        if task is not None and not task.done():
            task.cancel()
            return task
        return None

    async def _stream_listen(self, queue: asyncio.Queue[bytes | None]) -> None:
        session = None
        try:
            session = await self.orchestrator.asr.open(self.settings.input_sample_rate)
            # 松手前就上传；先等 150 ms，避开扬声器尾音
            await asyncio.sleep(0.15)
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                await session.push(chunk)
            text = await session.finish()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._asr_failed = True
            self._push({"type": "error", "message": f"语音识别失败：{exc}"})
            self._push({"type": "status", "state": "idle"})
            return
        finally:
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.close()
        text = (text or "").strip()
        if not text:
            self._push({"type": "status", "state": "idle"})
            self._push({"type": "notice", "message": "没有听清，再说一次？"})
            return
        self._begin_turn(text)


def _safe_render(renderer: PdfRenderer, index: int) -> None:
    with contextlib.suppress(Exception):
        renderer.render_jpeg(index)


class JsApi:
    """Narrow bridge exposed to the page; pywebview would otherwise export every attribute."""

    def __init__(self, app: App) -> None:
        self._app = app

    def get_bootstrap(self) -> dict[str, Any]:
        return self._app.get_bootstrap()

    def get_page(self, index: int | None = None) -> dict[str, Any]:
        return self._app.get_page(index)

    def get_page_text(self, index: int) -> str:
        return self._app.get_page_text(index)

    def goto_page(self, index: int) -> dict[str, Any]:
        return self._app.goto_page(index)

    def next_page(self) -> dict[str, Any]:
        return self._app.next_page()

    def prev_page(self) -> dict[str, Any]:
        return self._app.prev_page()

    def ask_text(self, text: str) -> dict[str, Any]:
        return self._app.ask_text(text)

    def start_listening(self) -> dict[str, Any]:
        return self._app.start_listening()

    def stop_listening(self) -> dict[str, Any]:
        return self._app.stop_listening()

    def interrupt(self) -> dict[str, Any]:
        return self._app.interrupt()

    def toggle_fullscreen(self) -> dict[str, Any]:
        return self._app.toggle_fullscreen()

    def quit_app(self) -> dict[str, Any]:
        return self._app.quit_app()
