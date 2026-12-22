r"""真实模型问答基准集跑分器（会花少量真实调用费）。

用法：
  .venv\Scripts\python.exe tools\eval_answers.py --dry-run   # 只校验题集，不花钱
  .venv\Scripts\python.exe tools\eval_answers.py             # 逐题问真实模型（先确认费用）

- 走临时数据目录（复制 data/settings.json），不碰真实 data/；
- 题目在 fixtures/eval/qa_set.json；关键词组全中才算过（每组命中任意一个词）；
- 只调答题模型（+可选的向量服务），不调识别/朗读；只打印题号、对错与耗时，不打印 Key。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QA_FILE = ROOT / "fixtures" / "eval" / "qa_set.json"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def matched(answer: str, groups: list[list[str]]) -> bool:
    """关键词组全中才算过：每组里命中任意一个词（忽略空白与大小写）。"""
    text = _norm(answer)
    return all(any(_norm(word) in text for word in group) for group in groups)


def load_set(path: Path = QA_FILE) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    if not items:
        raise ValueError("题集是空的")
    seen: set[str] = set()
    for item in items:
        ident = str(item.get("id") or "")
        if not ident or ident in seen:
            raise ValueError(f"题号缺失或重复：{ident!r}")
        seen.add(ident)
        if not str(item.get("question") or "").strip():
            raise ValueError(f"{ident} 没有题目")
        if not item.get("groups"):
            raise ValueError(f"{ident} 没有关键词组")
    return data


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


def main() -> int:
    data = load_set()
    items = data["items"]
    if "--dry-run" in sys.argv:
        print(json.dumps({"items": len(items), "ok": True}, ensure_ascii=False))
        return 0
    real_settings = ROOT / "data" / "settings.json"
    if not real_settings.exists():
        print("NO_REAL_SETTINGS")
        return 1
    with tempfile.TemporaryDirectory(prefix="dh-eval-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(real_settings, home / "settings.json")
        os.environ["DIGITAL_HUMAN_HOME"] = str(home)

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
        embedder = build_embedder(settings).embedder

        lesson_path = Path(data.get("lesson") or "fixtures/demo_lesson")
        if not lesson_path.is_absolute():
            lesson_path = ROOT / lesson_path
        main_path = Path(data.get("main") or "")
        if not main_path.is_absolute():
            main_path = ROOT / main_path
        lesson = load_lesson(lesson_path, main_file=main_path, settings=settings)

        async def run() -> dict:
            orch = Orchestrator(
                lesson, settings, asr=None, llm=llm, tts=SilentTts(),
                emit=lambda e: None, embedder=embedder,
            )
            if embedder is not None:
                await orch.retriever.prepare()
            rows = []
            for item in items:
                events: list[dict] = []
                orch.emit = events.append
                started = time.perf_counter()
                await orch.ask(item["question"], item.get("page"))
                elapsed = round((time.perf_counter() - started) * 1000, 1)
                answer = next(
                    (e.get("answer", "") for e in events if e.get("type") == "turn_end"), ""
                )
                ok = matched(answer, item["groups"])
                rows.append({
                    "id": item["id"], "ok": ok, "ms": elapsed,
                    "answer": answer[:200], "expect": item.get("expect", ""),
                })
            passed = sum(1 for row in rows if row["ok"])
            return {"total": len(rows), "passed": passed, "rows": rows}

        result = asyncio.run(run())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["passed"] == result["total"] else 3  # 3 = 有题没过，不是崩了


if __name__ == "__main__":
    raise SystemExit(main())
