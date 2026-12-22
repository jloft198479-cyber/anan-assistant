"""问答基准集本身的自检：题数够、题号不重、每题有关键词组、能 dry-run。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "fixtures" / "eval" / "qa_set.json"


def test_the_golden_qa_set_is_well_formed() -> None:
    data = json.loads(QA.read_text(encoding="utf-8"))
    items = data["items"]
    assert len(items) >= 20, "基准集至少 20 题才配当尺子"
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids)), "题号不能重复"
    for item in items:
        assert item["question"].strip(), item["id"]
        assert item["groups"] and all(group for group in item["groups"]), item["id"]
        for group in item["groups"]:
            assert all(isinstance(word, str) and word for word in group), item["id"]


def test_eval_runner_dry_run_needs_no_key_and_prints_count() -> None:
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "eval_answers.py"), "--dry-run"],
        check=False, capture_output=True, text=True, encoding="utf-8",
        cwd=str(ROOT), timeout=60,
    )
    assert out.returncode == 0, out.stderr[-500:]
    payload = json.loads(out.stdout)
    assert payload["ok"] is True and payload["items"] >= 20
