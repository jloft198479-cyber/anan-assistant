"""把一轮真实问答的每一句话、每一段声音的时间点打出来，用来查“话说到一半停了”。"""

from __future__ import annotations

import asyncio
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from digital_human.config import Settings, load_api_key
from digital_human.lesson import load_lesson
from digital_human.orchestrator import Orchestrator
from digital_human.providers import build_providers

RATE = 24000


async def main(lesson_path: str, page: int, question: str) -> None:
    key = load_api_key()
    settings = Settings(mock=False, api_key=key)
    lesson = load_lesson(Path(lesson_path))
    asr, llm, tts = build_providers(settings)
    started = time.monotonic()
    pcm_parts: list[bytes] = []
    pieces: list[tuple[float, str, str]] = []

    def emit(event: dict) -> None:
        kind = event.get("type")
        now = round(time.monotonic() - started, 2)
        if kind == "audio":
            pcm_parts.append(event["pcm"])
            pieces.append((now, kind, f"{len(event['pcm']) // 2 / RATE:.2f}s {len(event.get('words') or [])}词"))
        elif kind == "sentence":
            pieces.append((now, kind, event["text"]))
        elif kind == "notice":
            pieces.append((now, kind, event["message"]))
        elif kind in ("turn_end", "error"):
            pieces.append((now, kind, str(event.get("spoken") or event.get("message") or "")[:80]))

    orchestrator = Orchestrator(lesson, settings, asr, llm, tts, emit)
    await orchestrator.ask(question, page)

    for at, kind, detail in pieces:
        print(f"{at:7.2f} {kind:10s} {detail}")
    joined = b"".join(pcm_parts)
    print(f"总音频 {len(joined) / 2 / RATE:.2f}s，共 {len(pcm_parts)} 段")
    out = Path(".tmp/probe.wav")
    with wave.open(str(out), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(joined)
    print("写到", out)


if __name__ == "__main__":
    lesson = sys.argv[1] if len(sys.argv) > 1 else "7.1.pptx"
    page = int(sys.argv[2]) if len(sys.argv) > 2 else 16
    question = sys.argv[3] if len(sys.argv) > 3 else "这一页讲的是什么？请完整讲一遍。"
    asyncio.run(main(lesson, page, question))
