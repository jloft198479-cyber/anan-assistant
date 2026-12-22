r"""真实链路首字延迟探针（会花少量真实调用费）。

用法：.venv\Scripts\python.exe tools\measure_latency.py
- 走临时数据目录（把 data/settings.json 复制过去），不碰真实 data/；
- 用 fixtures/demo_lesson/函数的极限.pptx + 临时生成的约 1.8 万字教材；
- 只调答题模型与向量服务，不调识别/朗读；
- 只打印时间与模型名，不打印任何 Key。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class SilentTask:
    async def push(self, text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def audio(self):
        if False:
            yield None

    async def close(self) -> None:
        return None


class SilentTts:
    def open(self, *, rate: float = 1.0, pitch: float = 1.0):
        return SilentTask()


class _TimedEmbed:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls: list[tuple[int, float]] = []

    async def embed(self, texts):
        started = time.perf_counter()
        out = await self.inner.embed(texts)
        self.calls.append((len(texts), round((time.perf_counter() - started) * 1000, 1)))
        return out


def _make_textbook() -> str:
    """约 1.8 万字的多章教材：大过单份上限，走章地图 + 分批向量。"""
    parts: list[str] = []
    units = ["函数与极限", "导数与微分", "中值定理与应用", "不定积分"]
    core = (
        "这一节讨论{title}里的核心概念。定义要先看清条件，再记结论。"
        "推理步骤分三段写：先写出已知，再写变形依据，最后得到结论。"
        "常见错误是把充分条件当成必要条件，或者忽略了定义域的限制。"
        "课堂练习可以举一个反例帮助理解，批改时重点看步骤是否完整。"
        "证明题先设辅助函数，再验证端点处的符号，最后用零点定理收口。"
    )
    for index, title in enumerate(units, start=1):
        lines = [f"# 第{index}章 {title}", ""]
        for section in range(1, 7):
            body = core.format(title=title) * 7
            lines.append(f"## {index}.{section} {title}的要点{section}\n\n{body}")
        parts.append("\n\n".join(lines))
    return "\n\n".join(parts) + "\n"


async def _context_curve(settings, llm, book: str) -> dict:
    """量「材料全文进 system」时首字延迟随字数怎么长：给全文线定数字用。"""
    from digital_human.orchestrator import system_prompt
    from digital_human.providers.base import ProviderError

    base = system_prompt(False)
    rows = []
    for size in (8000, 30000, 60000):
        text = (book * 4)[:size]
        messages = [
            {
                "role": "system",
                "content": base
                + f"\n\n【桌上的材料】\n【资料：教材.md·全文】\n{text}\n\n"
                "以上是桌上的材料，不是对话内容。",
            },
            {"role": "user", "content": "请用一句话概括这份材料的主题。"},
        ]
        started = time.perf_counter()
        first: float | None = None
        out_chars = 0
        try:
            async for delta in llm.stream(messages, max_tokens=8):
                if first is None:
                    first = round((time.perf_counter() - started) * 1000, 1)
                out_chars += len(delta)
        except ProviderError as exc:
            rows.append({"chars": size, "error": f"{type(exc).__name__}: {exc}"})
            continue
        rows.append({
            "chars": size,
            "first_ms": first,
            "total_ms": round((time.perf_counter() - started) * 1000, 1),
            "out_chars": out_chars,
        })
    return {"model": settings.model, "context_curve": rows}


def main() -> int:
    real_settings = ROOT / "data" / "settings.json"
    if not real_settings.exists():
        print("NO_REAL_SETTINGS")
        return 1
    with tempfile.TemporaryDirectory(prefix="dh-latency-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(real_settings, home / "settings.json")
        os.environ["DIGITAL_HUMAN_HOME"] = str(home)

        folder = Path(tmp) / "lesson"
        folder.mkdir()
        shutil.copyfile(ROOT / "fixtures" / "demo_lesson" / "函数的极限.pptx",
                        folder / "函数的极限.pptx")
        book = _make_textbook()
        (folder / "高等数学教材.md").write_text(book, encoding="utf-8")

        from digital_human import config
        from digital_human.lesson import load_lesson
        from digital_human.orchestrator import Orchestrator
        from digital_human.providers import build_embedder, build_providers

        config.data_dir.cache_clear()
        settings = config.build_settings()
        if not settings.api_key:
            print("NO_API_KEY")
            return 1
        _asr, llm, _tts = build_providers(settings)
        if "--context-curve" in sys.argv:
            curve = asyncio.run(_context_curve(settings, llm, _make_textbook()))
            print(json.dumps(curve, ensure_ascii=False, indent=2))
            return 0
        embed_setup = build_embedder(settings)
        if embed_setup.embedder is None:
            print("NO_EMBEDDER", embed_setup.notice)
            return 1
        timed = _TimedEmbed(embed_setup.embedder)

        t0 = time.perf_counter()
        lesson = load_lesson(
            folder, main_file=folder / "函数的极限.pptx", settings=settings
        )
        parse_ms = round((time.perf_counter() - t0) * 1000, 1)

        t1 = time.perf_counter()
        orch = Orchestrator(
            lesson, settings, asr=None, llm=llm, tts=SilentTts(),
            emit=lambda e: None, embedder=timed,
        )
        init_ms = round((time.perf_counter() - t1) * 1000, 1)

        async def run() -> dict:
            out: dict = {
                "model": settings.model,
                "embed_model": settings.embed_model,
                "answer_style": settings.answer_style,
                "chunks": len(lesson.chunks),
                "book_chars": len(book),
                "parse_ms": parse_ms,
                "orchestrator_init_ms": init_ms,
                "ready_before_vectors_ms": round(parse_ms + init_ms, 1),
                "materials_full": orch.materials_full,
                "materials_chars": len(orch.corpus),
                "embed_notice": embed_setup.notice,
            }
            # 老代码在就绪前会阻塞等这件事（这里单独量出来做对照）
            t = time.perf_counter()
            await orch.retriever.prepare()
            out["vector_prepare_ms"] = round((time.perf_counter() - t) * 1000, 1)
            matrix = orch.retriever._matrix
            out["vector_chunks"] = int(matrix.shape[0]) if matrix is not None else 0
            out["embed_calls_so_far"] = list(timed.calls)

            questions = [
                "第一章讲了什么核心概念？",
                "把第一章里容易错的条件总结成三句话。",
                "第二章和第一章有什么联系，对比一下。",
            ]
            turns = []
            for question in questions:
                events: list[tuple[float, dict]] = []
                started = time.perf_counter()
                orch.emit = lambda event, s=started, bucket=events: bucket.append(
                    (round((time.perf_counter() - s) * 1000, 1), event)
                )
                await orch.ask(question, 1)
                first_text = next((ms for ms, e in events if e.get("type") == "answer_delta" and e.get("text")), None)
                first_sentence = next((ms for ms, e in events if e.get("type") == "sentence"), None)
                end = next((ms for ms, e in events if e.get("type") == "turn_end"), None)
                errors = [e.get("message") for _ms, e in events if e.get("type") == "error"]
                cites = [e.get("text") for _ms, e in events if e.get("type") == "citations"]
                answer = next((e.get("answer", "") for _ms, e in events if e.get("type") == "turn_end"), "")
                turns.append({
                    "question": question,
                    "first_text_ms": first_text,
                    "first_sentence_ms": first_sentence,
                    "turn_end_ms": end,
                    "answer_chars": len(answer),
                    "errors": errors,
                    "citations": cites[-1] if cites else "",
                })
            out["turns"] = turns
            out["embed_calls_total"] = list(timed.calls)
            out["embedder_notice"] = embed_setup.notice
            return out

        result = asyncio.run(run())
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
