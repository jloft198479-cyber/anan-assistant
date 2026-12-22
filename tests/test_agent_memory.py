"""数字人档案：记忆.md 读写，加上"旧账本不许复活"的两把锁。

`DIGITAL_HUMAN_HOME` 指到临时目录，不碰真实 data/agent。
"""

from __future__ import annotations

import pytest

from digital_human import agent_memory, config
from digital_human.config import Settings
from digital_human.lesson import Lesson
from digital_human.orchestrator import Orchestrator, system_prompt


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    # data_dir 带 lru_cache：不清理会继续指向上一个测试的目录，档案就串了
    config.data_dir.cache_clear()
    yield tmp_path
    config.data_dir.cache_clear()


def _general() -> Lesson:
    return Lesson(
        lesson_id="__general__",
        title="通用模式",
        root="",
        pdf_path=None,
        mode="text",
        slides=[],
        chunks=[],
        sources=[],
    )


def _build() -> Orchestrator:
    return Orchestrator(
        _general(), Settings(mock=True), asr=None, llm=None, tts=None, emit=lambda e: None
    )


def test_template_lands_on_first_run() -> None:
    folder = agent_memory.ensure_files()
    assert (folder / agent_memory.MEMORY_FILE).exists()


def test_template_no_longer_talks_about_classes_or_roll_call() -> None:
    """模板不许再把老师往班级/点名上引（OPT-2026-11-05）。"""
    assert "班上的情况" not in agent_memory.MEMORY_TEMPLATE
    assert "点名" not in agent_memory.MEMORY_TEMPLATE


def test_empty_template_reads_as_no_memory() -> None:
    """模板全是括号占位，老师没写就等于没档案——不能替他做主。"""
    agent_memory.ensure_files()
    assert agent_memory.read_memory() == ""


def test_written_memory_reaches_the_prompt() -> None:
    folder = agent_memory.ensure_files()
    (folder / agent_memory.MEMORY_FILE).write_text(
        "# 我是谁\n语文老师，教七年级两个班。\n", encoding="utf-8"
    )
    assert "语文老师" in agent_memory.read_memory()
    system = _build()._messages("你教什么？", None, [])[0]["content"]
    assert "【我的档案】" in system
    assert "语文老师" in system


def test_no_memory_keeps_the_prompt_byte_identical() -> None:
    """没写档案的课，提示词一个字都不该变——system 是缓存前缀。"""
    agent_memory.ensure_files()
    bare = system_prompt()
    assert bare == system_prompt(False, False, "", "")
    # 有档案只多那一块，别的地方一个字都不动
    with_memory = system_prompt(has_memory=True)
    assert len(with_memory) > len(bare)


def test_general_mode_never_guesses_a_page() -> None:
    """没课件时说"第几页"就是编——提示词里要明确禁止。"""
    agent_memory.ensure_files()
    user = _build()._messages("这节课讲什么", 5, [])[-1]["content"]
    assert "现在这份没有页码可跟" in user
    assert "【问题】这节课讲什么" in user


# ---------- 旧账本不许复活 ----------


def test_a_stray_class_folder_never_reaches_the_prompt() -> None:
    """旧的 `班级/<班>/` 万一还在硬盘上，也不许被读进档案或 system（OPT-2026-11-05）。

    起因是真事故：验收脚本把"极限"写进了班级记忆本，老师什么文件都没拖，
    它却张口说"这堂课讲极限"。这条锁的是"死目录不再被接上"。
    反向验证：把 `read_memory` 改回"通用 + 本班"拼接，这条立刻红。
    """
    folder = agent_memory.ensure_files()
    (folder / agent_memory.MEMORY_FILE).write_text(
        "# 我是谁\n数学老师。\n", encoding="utf-8"
    )
    stray = folder / "班级" / "初一12班"
    stray.mkdir(parents=True)
    (stray / agent_memory.MEMORY_FILE).write_text(
        "# 我是谁\n本班进度：极限第二章。\n", encoding="utf-8"
    )
    (stray / "课堂记忆.md").write_text(
        "# 课堂记忆\n\n- 2026-11-04 | 验收课 | 问：极限是什么 | 答：无限靠近\n",
        encoding="utf-8",
    )
    (folder / "当前班级.txt").write_text("初一12班", encoding="utf-8")

    assert "本班" not in agent_memory.read_memory()
    assert "极限" not in agent_memory.read_memory()

    system = _build()._messages("这堂课讲什么？", None, [])[0]["content"]
    assert "本班" not in system
    assert "极限" not in system


def test_old_course_book_never_reaches_the_prompt(tmp_path) -> None:
    """拆掉课堂账本（D13/D21）后，硬盘上残留的 `courses/` 本子一个字都不许进 system。

    反向验证：把 `【前几节课的记录】` 那段拼回 `_messages`，这条立刻红。
    """
    from digital_human import config

    book = config.data_dir() / "courses" / "deck-fake"
    book.mkdir(parents=True)
    (book / "课堂记忆.md").write_text(
        "# 课堂记忆\n\n- 2026-11-04 | 旧课件 | 问：上一批的事 | 答：不该带过来\n",
        encoding="utf-8",
    )
    system = _build()._messages("现在讲哪了", None, [])[0]["content"]
    assert "前几节课" not in system
    assert "不该带过来" not in system


def test_agent_memory_has_no_record_bookkeeping() -> None:
    """档案模块只剩 `记忆.md`：课堂记录那套 API 整条拔掉，别好心加回来。"""
    for gone in ("record_book", "append_record", "read_records", "clear_records"):
        assert not hasattr(agent_memory, gone), gone

