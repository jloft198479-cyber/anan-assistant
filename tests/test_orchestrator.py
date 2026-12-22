from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

import digital_human.orchestrator as orchestrator_module
from digital_human import agent_memory, config, funnel
from digital_human.config import Settings
from digital_human.lesson import ChunkRecord, Lesson, SlideRecord, _merge_pieces, _split_text
from digital_human.models import platform
from digital_human.orchestrator import (
    GENERIC_TURN_ERROR,
    HISTORY_TURNS,
    LECTURE_BUDGET,
    Orchestrator,
    SentenceBuffer,
    ToneStripper,
    _AnswerVoice,
    _lecture_slice,
    _wants_lecture,
    system_prompt,
    turn_error_hint,
)
from digital_human.providers.aliyun import ProviderError
from digital_human.providers.base import TtsChunk


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    """档案和课堂记忆都落在临时目录：测试不许往老师真实的 data/agent 里写。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    yield tmp_path
    config.data_dir.cache_clear()


class SilentTask:
    async def push(self, text: str) -> None:
        return None

    async def finish(self) -> None:
        return None

    async def audio(self):
        if False:
            yield TtsChunk(pcm=b"")

    async def close(self) -> None:
        return None


class SilentTts:
    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> SilentTask:
        return SilentTask()


class LongLlm:
    def __init__(self, text: str) -> None:
        self.text = text

    async def _stream(self) -> AsyncIterator[str]:
        for index in range(0, len(self.text), 3):
            yield self.text[index : index + 3]

    def stream(self, messages, *, max_tokens: int = 300):
        del messages, max_tokens
        return self._stream()


class RecordingLlm(LongLlm):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.messages: list[dict[str, str]] | None = None

    def stream(self, messages, *, max_tokens: int = 300):
        self.messages = messages
        return super().stream(messages, max_tokens=max_tokens)


def make_lesson() -> Lesson:
    return Lesson(
        lesson_id="test",
        title="极限",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="极限", text="极限的直观定义。")],
        chunks=[
            ChunkRecord(
                id=1,
                page=1,
                source="主课件第 1 张",
                text="极限的直观定义。",
                heading="极限",
                file="课件.pptx",
            )
        ],
        sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
    )


def make_huge_lesson() -> Lesson:
    """超过整条水闸的一份材料：扁平后照样只按预算给摘录，不再整份塞。"""
    big = "字" * (funnel.SUPPLEMENT_FULL_LIMIT + 5000)
    return Lesson(
        lesson_id="huge",
        title="整本书",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="第一章", text=big)],
        chunks=[
            ChunkRecord(
                id=1, page=1, source="主课件第 1 张", text=big,
                heading="第一章", file="课件.pptx",
            )
        ],
        sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
    )


def make_lesson_with(files: dict[str, str]) -> Lesson:
    """主讲件一页 + 同级资料；资料按真实切法（700 字一片、相邻重叠 100）切开。"""
    chunks = [
        ChunkRecord(id=1, page=1, source="主课件第 1 张", text="屏幕上的话。", heading="第一页")
    ]
    for name, body in files.items():
        for piece in _split_text(body):
            chunks.append(
                ChunkRecord(
                    id=len(chunks) + 1,
                    page=None,
                    source=name,
                    text=piece,
                    heading="第一节",
                )
            )
    return Lesson(
        lesson_id="sup",
        title="有资料",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="第一页", text="屏幕上的话。")],
        chunks=chunks,
        sources=[],
    )


def test_overlapping_pieces_are_stitched_back_without_repeats() -> None:
    text = "".join(f"{index:04d}" for index in range(500))
    assert _merge_pieces([text[:700], text[600:]]) == text


def test_first_sentence_stops_at_punctuation() -> None:
    buffer = SentenceBuffer()
    pieces = buffer.push("先说结论。再解释原因。")
    assert pieces[0] == ("先说结论。", True)
    assert pieces[1] == ("再解释原因。", False)


def test_first_sentence_falls_back_only_when_there_is_no_punctuation_at_all() -> None:
    """一句到底没标点才兜底：20 字开始等，最迟 28 字切（§3.0 数值收口）。"""
    buffer = SentenceBuffer()
    pieces = buffer.push("这是一个没有标点而且很长很长的第一句话还继续往下说的确没有标点")
    assert pieces
    assert len(pieces[0][0]) == 28
    assert pieces[0][1] is True


def test_the_first_sentence_is_not_cut_in_the_middle_of_a_word() -> None:
    """25 字上下带句号的开场句，要等句号；以前 20 字就切，会断成“…取值／范围。”。"""
    buffer = SentenceBuffer()
    pieces = buffer.push("这道题考的是牛顿第二定律的适用条件和取值范围。我们一步一步来。")
    assert pieces[0][0] == "这道题考的是牛顿第二定律的适用条件和取值范围。"


def test_first_sentence_waits_past_ten_chars_for_the_punctuation() -> None:
    """以前 10 字就硬切，会把一句话断在词中间；现在等到标点再切。"""
    buffer = SentenceBuffer()
    pieces = buffer.push("这道题考的是牛顿第二定律。我们先把受力分析做清楚。")
    assert pieces[0] == ("这道题考的是牛顿第二定律。", True)


def test_first_sentence_keeps_closing_quote() -> None:
    buffer = SentenceBuffer()
    pieces = buffer.push("他说：“好。”然后走了。")
    assert pieces[0] == ("他说：“好。”", True)


def test_media_page_without_text_says_cannot_see() -> None:
    """媒体页没有文字、画面也没读出来：直接说“这页只有画面”，不许拿别页顶。"""
    lesson = make_lesson()
    lesson.slides.append(
        SlideRecord(
            index=2, title="", text="", notes="", show_index=2,
            image_status="unavailable", has_media=True,
        )
    )

    class NeverLlm:
        called = False

        def stream(self, messages, *, max_tokens: int = 300):
            del messages, max_tokens
            self.called = True

            async def empty() -> AsyncIterator[str]:
                if False:
                    yield ""

            return empty()

    llm = NeverLlm()
    events: list[dict] = []
    orchestrator = Orchestrator(
        lesson,
        Settings(mock=True, cross_page=True),
        asr=None,  # type: ignore[arg-type]
        llm=llm,  # type: ignore[arg-type]
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("这页讲什么", 2))
    end = events[-1]
    assert end["type"] == "turn_end"
    assert end["answer"] == "这页只有画面，我看不到。"
    assert end["media_unavailable"] is True
    assert llm.called is False, "画面读不出且没有文字时，不该让模型拿别页内容来编"


def test_a_long_answer_is_spoken_whole_and_the_first_sentence_is_short() -> None:
    """长回答一口气念完（D27）：口播不再有任何字数闸，首句仍旧短（先出声）。"""
    long_answer = "极限是描述变化趋势的概念" * 60 + "。"
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm(long_answer),
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("极限是什么？", 1))

    types = [event["type"] for event in events]
    assert types[0] == "turn_start"
    assert types[-1] == "turn_end"
    turn_end = events[-1]
    assert turn_end["truncated"] is False
    assert "has_more" not in turn_end, "分段追问这套机制已经随口播预算一起拔掉"
    assert turn_end["spoken"] == turn_end["answer"], "念出来的该是整段答案，不是半截"
    assert len(turn_end["spoken"]) > 500
    first_sentence = next(event for event in events if event["type"] == "sentence")
    assert len(first_sentence["text"]) <= 28
    assert len(orchestrator.history) == 2


def test_the_spoken_budget_machinery_is_gone() -> None:
    """口播预算整条不在了：设置项、`_spoken_limit`、「接着讲」都没有残留。

    留着任何一件，长回答都还会在某一句被静悄悄掐掉——而老师找不到那个按钮。
    """
    from digital_human.config import Settings as _Settings

    assert not hasattr(Orchestrator, "_spoken_limit")
    assert not hasattr(Orchestrator, "continue_speech")
    assert not hasattr(_Settings(), "max_spoken_chars")


# ---------- 课件是参考材料，不是知识边界 ----------


def test_persona_is_put_at_the_top_without_overriding_the_rules() -> None:
    """人设只改口吻和措辞：放在提示词最前面，同时明说不许盖掉硬约束。"""
    text = system_prompt(persona="调皮可爱，爱开玩笑")
    assert text.startswith("你的人设：调皮可爱，爱开玩笑")
    assert "不改变下面的硬约束" in text
    assert "先说结论" in text


def test_no_persona_keeps_the_prompt_exactly_as_before() -> None:
    """没写人设的课不该多付一分钱：提示词和旧版一字不差。"""
    assert system_prompt() == system_prompt(persona="")
    assert "你的人设" not in system_prompt()


def test_identity_sentence_matches_the_product_positioning() -> None:
    """身份句按产品定位写：形象化的文件问答助手，不是「只在上课时」的课件助教。

    这行在 system 缓存前缀里，换词会换整套前缀、要连着首答延迟一起实测；
    这条锁防的是有人把「课堂助教 / 课件中心」的旧说法改回来。
    """
    text = system_prompt()
    assert "文件问答助手" in text
    assert "你是一位数字人助教" not in text
    assert "老师上课时" not in text


def test_orchestrator_carries_the_settings_persona_into_the_system() -> None:
    """设置里存的人设要真的进到这一轮的 system，不能只存在配置里。"""
    orchestrator, _events = _build(LongLlm("好。"), persona="说话干脆，先给结论")
    system = orchestrator._messages("问", 1, [])[0]["content"]
    assert "说话干脆，先给结论" in system


def test_default_prompt_lets_it_think_beyond_the_material() -> None:
    """默认要让模型用自己的知识补：举例、打比方、出题都靠它自己。"""
    text = system_prompt()
    assert "不是你的知识边界" in text
    assert "补充一点" in text
    assert "只根据" not in text


def test_课件自身的细节仍然不许编() -> None:
    """放开学科知识，但"这页第几张图"这类细节必须有据，否则会和屏幕打架。"""
    text = system_prompt()
    assert "就别编" in text


def test_open_prompt_answers_off_topic_questions_as_plain_chat() -> None:
    """问课件外的事（天气、闲聊）：当普通对话正常答，别硬扯课件、别说"课件里没有"。

    旧提示词写的是"一句话带过，别展开"——等于老师随口聊一句，助教敷衍一句。
    模式不按提问猜，带不带课件只看有没有选课件/在放映；无关问题就正常聊。
    """
    text = system_prompt()
    assert "普通对话" in text
    assert "不要说“材料里没有”" in text
    assert "更不要提页码" in text
    assert "一句话带过" not in text


def test_strict_prompt_forbids_leaving_the_material() -> None:
    """公开课用的回退档：宁可说没讲，也不发挥。"""
    text = system_prompt(strict=True)
    assert "只根据" in text
    assert "补充一点" not in text


def test_prompt_tells_it_to_speak_with_variation() -> None:
    """语气第一版不改语音参数，改的是"写出来的话有没有起伏"：短句、该感叹就感叹、
    别拿书面套话开场。严格档也一样——它只管能不能用课件外的知识，不管说话平不平。
    """
    for text in (system_prompt(), system_prompt(strict=True)):
        assert "电报体" in text
        assert "感叹号" in text
        assert "综上所述" in text


def test_no_word_count_cap_lives_in_the_prompt() -> None:
    """句子长度只归 SentenceBuffer 管（§3.0）：提示词里不许再出现字数上限。

    两处都写数值就会互相顶——提示词压到 15 字，切句层再按 20 字兜底，白写。
    """
    for text in (system_prompt(), system_prompt(strict=True), system_prompt(has_memory=True)):
        assert "不超过 15 个字" not in text
        assert "别超过 25 字" not in text
        assert "字以内" not in text


def test_the_two_modes_differ_only_in_the_declared_table() -> None:
    """两档差异全部声明在 _MODE_RULES 里：键一模一样，拼装只按 _MODE_ORDER 走。

    `lecture` 是串讲那一轮 user 侧的口径，不进 system，所以不在 `_MODE_ORDER` 里；
    但它同样两档各写一份，不许只在某一档存在。
    """
    from digital_human.orchestrator import _MODE_ORDER, _MODE_RULES

    assert set(_MODE_RULES) == {"strict", "open"}
    assert set(_MODE_RULES["strict"]) == set(_MODE_ORDER) | {"lecture"}
    assert set(_MODE_RULES["open"]) == set(_MODE_ORDER) | {"lecture"}


def test_open_mode_lets_it_paraphrase_and_use_classroom_bridges() -> None:
    """日常课不该照着原文念：要换成自己的话，允许课堂过渡，允许口头分点。"""
    text = system_prompt()
    assert "换成你自己的说法" in text
    assert "整句照抄原文" in text
    assert "我们来看" in text
    assert "第一…第二…" in text
    assert "材料里怎么写就怎么讲" not in text


def test_strict_mode_keeps_the_quotes_and_still_forbids_wandering() -> None:
    """公开课：口径贴原文、可以整句照引；举例打比方出题一律不许。"""
    text = system_prompt(strict=True)
    assert "可以整句照引" in text
    assert "不许超出材料举例" in text
    assert "补充一点" not in text
    assert "换成你自己的说法" not in text
    assert "我们来看" not in text


def test_both_modes_share_the_same_bottom_line() -> None:
    """两档都不能松的底线：材料自身的细节不许编，语气标签必须带。"""
    for text in (system_prompt(), system_prompt(strict=True)):
        assert "就别编" in text
        assert "数字、定义和结论" in text
        assert "[讲解]/[鼓励]/[提醒]/[思考]" in text


def test_orchestrator_picks_prompt_by_setting() -> None:
    def build(strict: bool) -> Orchestrator:
        return Orchestrator(
            make_lesson(),
            Settings(mock=True, strict_grounding=strict),
            asr=None,  # type: ignore[arg-type]
            llm=LongLlm("好。"),
            tts=SilentTts(),  # type: ignore[arg-type]
            emit=lambda event: None,
        )

    assert "不是你的知识边界" in build(False)._messages("问", 1, [])[0]["content"]
    assert "只根据" in build(True)._messages("问", 1, [])[0]["content"]


def test_whole_deck_corpus_keeps_text_read_from_picture_pages() -> None:
    """图片页没有正文，字是看图模型抄来的：漏掉它，换页问就答不上。"""
    from digital_human.lesson import _build_chunks

    lesson = make_lesson()
    slides = [
        SlideRecord(
            index=1, title="风景", text="", image_text="一湖碧水，后面是雪山和松林。"
        )
    ]
    lesson.chunks = _build_chunks(slides, [], [], "课件.pptx")
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    assert "风景" in orchestrator.corpus
    assert "一湖碧水" in orchestrator.corpus


def test_huge_material_is_capped_by_the_budget() -> None:
    """扁平后没有"主讲件全给"：再大的文件也只按 3 万字水闸给摘录。"""
    orchestrator, _ = _build(LongLlm("好。"), make_huge_lesson())
    assert 0 < len(orchestrator.corpus) <= 32000
    calls = _spy_search(orchestrator)
    asyncio.run(orchestrator.ask("第一章讲什么？", 1))
    assert calls == ["第一章讲什么？"], "每轮都要捞证据"


def test_deep_style_gets_more_generation_room_than_fast() -> None:
    """生成长度不再被 120/250 口播绑死：两档都给足安全余量。"""
    class BudgetLlm(LongLlm):
        def __init__(self, text: str) -> None:
            super().__init__(text)
            self.budget = 0

        def stream(self, messages, *, max_tokens: int = 300):
            self.budget = max_tokens
            return super().stream(messages, max_tokens=max_tokens)

    budgets: dict[str, int] = {}
    for style in ("fast", "deep"):
        llm = BudgetLlm("好。")
        orchestrator = Orchestrator(
            make_lesson(),
            Settings(mock=True, answer_style=style),
            asr=None,  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
            tts=SilentTts(),  # type: ignore[arg-type]
            emit=lambda event: None,
        )
        asyncio.run(orchestrator.ask("问", 1))
        budgets[style] = llm.budget

    assert budgets["fast"] >= 1600
    assert budgets["deep"] >= 1600


class EmptyLlm:
    """一个字都不吐的模型：模拟空响应。"""

    def stream(self, messages, *, max_tokens: int = 300):
        del messages, max_tokens

        async def empty() -> AsyncIterator[str]:
            if False:
                yield ""

        return empty()


def test_empty_answer_does_not_blame_the_lesson() -> None:
    """空响应不等于"课件里没讲"，旧文案会把老师引到错方向。"""
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=EmptyLlm(),  # type: ignore[arg-type]
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("极限是什么？", 1))

    assert events[-1]["type"] == "turn_end"
    assert "课件里没有讲这一点" not in events[-1]["spoken"]
    assert events[-1]["spoken"].strip()


def test_citations_include_pages_and_sources_and_carry_a_display_line() -> None:
    """回答出处既要有页码也要有资料名，并带上可直接显示的「参考：…」一句。"""
    from digital_human.orchestrator import _citations, _citations_text
    from digital_human.retrieval import Hit

    lesson = make_lesson()
    source_chunk = ChunkRecord(
        id=2, page=None, source="教材.md", text="光合作用。", file="教材.md"
    )
    items = _citations([Hit(lesson.chunks[0], 1.0), Hit(source_chunk, 0.5)], lesson)
    assert [item["page"] for item in items] == [1, None]
    assert _citations_text(items) == "参考：第 1 页、《教材》"

    orchestrator, events = _build(
        LongLlm("好。"), make_lesson_with({"教材.md": "极限的直观定义。" * 60})
    )
    asyncio.run(orchestrator.ask("极限的直观定义", 1))
    cited = [event for event in events if event["type"] == "citations"]
    assert cited and cited[0]["text"].startswith("参考：")


def test_prompt_says_map_not_full_text_for_big_files() -> None:
    """大文件只进了目录/章地图时，提示词不能再说「原文在系统提示里」（复查 P2-5）。"""
    small, _ = _build(LongLlm("好。"), make_lesson())
    assert small.materials_full is True
    user = small._messages("极限是什么", 1, [])[-1]["content"]
    assert "原文在系统提示里" in user

    huge, _ = _build(LongLlm("好。"), make_huge_lesson())
    assert huge.materials_full is False
    user = huge._messages("第一章讲什么", 1, [])[-1]["content"]
    assert "原文在系统提示里" not in user
    assert "不全在系统提示里" in user and "目录和章地图" in user


def test_current_page_text_is_no_longer_silently_cut_at_1200() -> None:
    """当前页原文整页给，不在 1200 字处被无声截断（复查 P2-7）。"""
    orchestrator, _ = _build(LongLlm("好。"))
    long_text = "甲" * 3000
    orchestrator.lesson.slides[0].text = long_text
    user = orchestrator._messages("这一页讲什么", 1, [])[-1]["content"]
    assert long_text in user


# ---------- 只补信息、不加规则：让它记得自己刚说过什么 ----------


def _build(llm, lesson=None, **settings_kwargs) -> tuple[Orchestrator, list[dict]]:
    events: list[dict] = []
    orchestrator = Orchestrator(
        lesson or make_lesson(),
        Settings(mock=True, **settings_kwargs),
        asr=None,  # type: ignore[arg-type]
        llm=llm,
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    return orchestrator, events


# ---------- 只补信息、不加规则：让它记得自己刚说过什么 ----------


def _build(llm, lesson=None, **settings_kwargs) -> tuple[Orchestrator, list[dict]]:
    events: list[dict] = []
    orchestrator = Orchestrator(
        lesson or make_lesson(),
        Settings(mock=True, **settings_kwargs),
        asr=None,  # type: ignore[arg-type]
        llm=llm,
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    return orchestrator, events


def test_history_keeps_six_turns_so_it_remembers_its_own_quiz() -> None:
    orchestrator, _ = _build(LongLlm("好。"))
    for index in range(9):
        asyncio.run(orchestrator.ask(f"第 {index} 个问题", 1))

    assert len(orchestrator.history) == HISTORY_TURNS * 2
    assert orchestrator.history[-2]["content"] == "第 8 个问题"
    assert orchestrator.history[0]["content"] == "第 3 个问题"


# ---------- 跨页检索默认关：别把别的页的题塞进它嘴里 ----------


def _spy_search(orchestrator: Orchestrator) -> list[str]:
    calls: list[str] = []

    def search(question, **kwargs):
        calls.append(question)
        return []

    orchestrator.retriever.search = search  # type: ignore[method-assign]
    return calls


def test_every_turn_searches_evidence() -> None:
    """每轮都捞一次证据：材料里有，回答才能回指页码/资料。"""
    orchestrator, _ = _build(LongLlm("好。"))
    calls = _spy_search(orchestrator)
    asyncio.run(orchestrator.ask("这个题我不会，你给我讲讲。", 1))
    assert calls == ["这个题我不会，你给我讲讲。"]


# ---------- 旧课堂账本不许复活（D13 / D21） ----------


def test_no_record_book_reaches_the_prompt(tmp_path) -> None:
    """硬盘上残留的课堂记忆本，一个字都不许再进 system。

    预置三本已退役的本子（通用本 / 自学本 / 班级本）各写一句带记号的话：
    只断"不新建"是假绿——把读取分支接回去，测试照样绿，老师却会重新看见
    上一批文件的事。这条断的是**读**。
    """
    agent_memory.ensure_files()
    root = agent_memory.agent_dir()
    stale = "- 2026-11-04 | 旧课件 | 问：串味记号 | 答：不许出现在这一轮\n"
    for book in (root, root / "自学", root / "班级" / "初一12班"):
        book.mkdir(parents=True, exist_ok=True)
        (book / "课堂记忆.md").write_text(f"# 课堂记忆\n\n{stale}", encoding="utf-8")
    (root / "当前班级.txt").write_text("初一12班", encoding="utf-8")
    deck = tmp_path / "课件.pptx"
    deck.write_bytes(b"x")
    lesson = make_lesson()
    lesson.root = str(deck)

    orchestrator, _ = _build(LongLlm("好。"), lesson=lesson)
    asyncio.run(orchestrator.ask("这一批讲到哪了", 1))

    system = orchestrator._messages("再问一句", 1, [])[0]["content"]
    assert "串味记号" not in system
    assert "前几节课" not in system



def test_cross_page_is_an_escape_hatch_that_forces_retrieval() -> None:
    """--cross-page 不再是死参数：开着就退回"只按页检索"，整份材料不进上下文。"""
    orchestrator, _ = _build(LongLlm("好。"), cross_page=True)
    calls = _spy_search(orchestrator)
    asyncio.run(orchestrator.ask("整节课讲了什么？", 1))
    assert calls == ["整节课讲了什么？"]
    assert orchestrator.corpus == ""
    hits = orchestrator.retriever.search("整节课讲了什么？", current_page=1, top_k=3)
    messages = orchestrator._messages("整节课讲了什么？", 1, hits)
    assert "\n\n【本课材料】\n" not in messages[0]["content"]
    assert "【当前页】第 1 页" in messages[-1]["content"]


# ---------- 同级资料：小的全文、大的目录 ----------


def test_supplement_is_read_in_full_and_goes_into_system() -> None:
    """老师自己写的备案几千字：整份进 system，切片的重叠要裁掉，不能念两遍。"""
    body = "".join(f"第{index}条：这一条讲的是德育目标。\n" for index in range(80))
    lesson = make_lesson_with({"教学备案.md": body})
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    system = orchestrator._messages("德育目标怎么定的", 1, [])[0]["content"]
    assert "【资料：教学备案.md·全文】" in system
    assert system.count("这一条讲的是德育目标。") == 80


def test_big_supplement_is_searched_not_dumped_in_full() -> None:
    """出版社的教材几万字：system 里只留一张地图（目录），正文拿问题去现捞（D23）。

    以前这种文件整份不进 system 连"有这份东西"都不提；地图让模型知道有这么一本，
    问到哪一节再由检索把那一节的原文端上来。
    """
    noise = "".join(f"第{index}段讲别的事。" for index in range(6000))
    lesson = make_lesson_with({"教材.md": noise + "屏幕上的话。这里讲了极限的定义。"})
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    system = orchestrator._messages("问", 1, [])[0]["content"]
    assert "【资料：教材.md·目录】" in system, "大文件在 system 里连张地图都没有"
    assert "【资料：教材.md·全文】" not in system
    assert "【资料：教材.md·相关段落】" not in system      # 正文不常驻，问时才取
    hits = orchestrator.retriever.search("极限的定义", current_page=1, top_k=3)
    user = orchestrator._messages("极限的定义", 1, hits)[-1]["content"]
    assert "教材.md" in user and "极限的定义" in user
    assert len(system) + len(user) < 12000


def test_a_hit_reaches_the_prompt_whole_not_cut_at_five_hundred() -> None:
    """捞到的那一段整段端上来，不再在 500 字处腰斩（D25 那条硬约束）。

    反向验证：把 `hit.chunk.text[:500]` 装回去，尾巴上那句答案就进不了提示词，这条红。
    """
    body = "这段一路讲下去没有断。" * 50 + "答案在这段尾巴上：选 B。"
    orchestrator, _ = _build(LongLlm("好。"), make_lesson_with({"教参.md": body}))
    hits = orchestrator.retriever.search("答案在这段尾巴上", current_page=1, top_k=6)
    assert hits, "这句没被捞到，测试本身失效"

    user = orchestrator._messages("答案是什么", 1, hits)[-1]["content"]
    assert "选 B" in user, "答案在段落尾巴上，被 500 字闸砍掉了"


def test_total_budget_degrades_to_related_or_toc() -> None:
    """三份都在单份上限内，但加起来超总量：按文件名补满，剩下的走检索/退回目录。"""
    size = funnel.SUPPLEMENT_BUDGET // 3 + 1000
    files = {
        "a-备案.md": "甲" * size,
        "b-学案.md": "乙" * size,
        "c-教案.md": "丙" * size,
    }
    orchestrator, _ = _build(LongLlm("好。"), make_lesson_with(files))
    system = orchestrator._messages("问", 1, [])[0]["content"]
    assert "【资料：a-备案.md·全文】" in system
    assert "【资料：b-学案.md·全文】" in system
    # 丙跟这一课一个字都对不上：捞不到东西就退回目录，别给空块
    assert "【资料：c-教案.md·目录】" in system
    assert len(system) < funnel.SUPPLEMENT_BUDGET + 6000


def test_lock_files_never_become_material() -> None:
    lesson = make_lesson_with({"~$7.2.pptx": "锁文件", "备案.md": "正文。" * 100})
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    assert "锁文件" not in orchestrator.corpus
    assert "【资料：备案.md·全文】" in orchestrator.corpus


def test_system_stays_identical_across_turns() -> None:
    """缓存靠前缀：问完一轮，system 必须一字不变。"""
    orchestrator, _ = _build(LongLlm("好。"), make_lesson_with({"备案.md": "目标。" * 200}))
    before = orchestrator._messages("问", 1, [])[0]["content"]
    asyncio.run(orchestrator.ask("问", 1))
    assert orchestrator._messages("再问一句", 1, [])[0]["content"] == before


def test_whole_lesson_goes_into_system_not_user() -> None:
    """材料必须在 system：放 user 会落在每轮都变的 history 之后，缓存全废。"""
    from digital_human.lesson import _build_chunks

    slides = [
        SlideRecord(index=1, title="第一页", text="开场。"),
        SlideRecord(index=2, title="第二页", text="中段。"),
        SlideRecord(index=3, title="第三页", text="收尾。"),
    ]
    lesson = Lesson(
        lesson_id="test",
        title="三页",
        root=".",
        pdf_path=None,
        mode="text",
        slides=slides,
        chunks=_build_chunks(slides, [], [], "课件.pptx"),
        sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
    )
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    system, user = (
        orchestrator._messages("第 2 页讲什么？", 2, [])[0]["content"],
        orchestrator._messages("第 2 页讲什么？", 2, [])[-1]["content"],
    )
    assert "【桌上的材料】" in system
    assert "开场。" in system and "收尾。" in system
    # 当前页单独再贴一次原文：八万字里让模型自己找第 N 页会串页；
    # 整份材料仍只在 system，别的页不在 user 里重复。
    assert "【当前页】第 2 页" in user
    assert "中段。" in user
    assert "开场。" not in user and "收尾。" not in user
    assert "【材料摘录】" not in user


# ---------- 备课补好的章地图要进当轮提示词（D2） ----------


def _big_chaptered_lesson() -> Lesson:
    """一本三章、大过单份上限的 md：只有备课那一次才做得出一张章地图。"""
    filler = "甲" * (funnel.SUPPLEMENT_FULL_LIMIT // 2)
    book = {
        "第一章 力学": "力是物体间的相互作用。" + filler,
        "第二章 热学": "热是分子无规则运动的宏观表现。" + filler,
        "第三章 光学": "光既有波动性也有粒子性。" + filler,
    }
    chunks = [
        ChunkRecord(id=1, page=1, source="主课件第 1 张", text="屏幕上的话。",
                    heading="第 1 页", file="主课件.pptx")
    ]
    for heading, body in book.items():
        for piece in _split_text(body):
            chunks.append(
                ChunkRecord(id=len(chunks) + 1, page=None, source="物理.md",
                            text=piece, heading=heading, kind="supplement")
            )
    return Lesson(
        lesson_id="map", title="一节课", root=".", pdf_path=None, mode="text",
        slides=[SlideRecord(index=1, title="", text="屏幕上的话。")],
        chunks=chunks,
        sources=[
            {"name": "主课件.pptx", "type": "pptx", "role": "main"},
            {"name": "物理.md", "type": "md", "role": "supplement"},
        ],
    )


def test_refreshing_the_prompt_picks_up_the_map_the_prep_just_wrote() -> None:
    """挂载时地图还没做出来，备课补上后 `refresh_materials()` 得让当轮提示词看见它（D2）。

    docx/md 不因笔记更新而重挂：地图只进了缓存、不进这一句回答的 system，
    等于白做。这条用例拆掉 refresh 就红。
    """
    import digital_human.funnel as funnel_module

    funnel_module._FILES.clear()
    funnel_module._PEELS.clear()
    calls: list[str] = []

    def hook(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    orchestrator, _ = _build(LongLlm("好。"), _big_chaptered_lesson())
    assert "的一句话" not in orchestrator.materials          # 挂载：地图还是空的

    funnel_module.build(
        orchestrator.lesson, settings=orchestrator.settings,
        defer_large=True, summarize=hook,
    )
    assert calls == ["物理.md"]                              # 备课：补摘一次

    orchestrator.refresh_materials()
    assert "第一章 力学：" in orchestrator.materials
    assert "力学的一句话" in orchestrator.materials


# ---------- 备课笔记：只给当前页那一段 ----------


def _with_notes(notes: dict[int, str]) -> Orchestrator:
    return Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("好。"),
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=lambda event: None,
        page_notes=notes,
    )


def test_prepared_note_goes_into_the_prompt_for_the_current_page() -> None:
    """备好的课要用得上：这一页的笔记必须出现在提示词里。"""
    messages = _with_notes(
        {1: "学生常把极限和函数值混为一谈", 2: "第二页才讲的秘密"}
    )._messages("为什么", 1, [])
    prompt = messages[-1]["content"]
    whole = "\n".join(item["content"] for item in messages)
    assert "【页笔记·本页相关】" in prompt
    assert "学生常把极限和函数值混为一谈" in prompt
    # 后面那一页的笔记不能提前给：给了就等着它念老师还没翻到的地方。
    # 课件原文可以整份给，备课笔记始终只给当前页——这条边界不能被全文化冲掉。
    assert "第二页才讲的秘密" not in whole


def test_without_a_note_the_prompt_stays_as_it_was() -> None:
    """没备课的课跟以前一字不差：新加的东西不能悄悄改变默认效果。"""
    prompt = _with_notes({})._messages("为什么", 1, [])[-1]["content"]
    assert "页笔记" not in prompt and "备课笔记" not in prompt
    assert "【当前页】第 1 页" in prompt


def test_strict_mode_still_requires_evidence() -> None:
    """公开课回退档：笔记可以当依据，但不许跳出材料自由发挥。"""
    text = system_prompt(strict=True)
    assert "页笔记" in text
    assert "只根据" in text


# ---------- 一次回答只用一条语音任务 ----------

_PCM = b"\x10\x27" * 240


class FakeTts:
    """按需吐声音的假合成端：能数清开了几条任务、每句话进了哪一条。"""

    def __init__(
        self,
        scripts: list[list[bytes]] | None = None,
        *,
        fails: set[int] | None = None,
        drops: set[int] | None = None,
        gated: bool = True,
    ) -> None:
        self.scripts = scripts or []
        self.fails = fails or set()
        self.drops = drops or set()       # 这些任务一推就断：字根本没送到服务端
        self.gated = gated
        self.opens = 0
        self.pushes: list[tuple[int, str]] = []
        self.closed: list[int] = []
        self.open_kwargs: list[tuple[float, float]] = []

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> FakeTask:
        self.opens += 1
        self.open_kwargs.append((rate, pitch))
        return FakeTask(self, self.opens)


class FakeTask:
    def __init__(self, owner: FakeTts, index: int) -> None:
        self.owner = owner
        self.index = index
        self.gate = asyncio.Event()
        if not owner.gated:
            self.gate.set()

    async def push(self, text: str) -> None:
        if self.index in self.owner.drops:
            raise ProviderError("语音合成连接中断")
        self.owner.pushes.append((self.index, text))

    async def finish(self) -> None:
        self.gate.set()

    async def audio(self):
        await self.gate.wait()
        script = self.owner.scripts[self.index - 1] if self.index <= len(self.owner.scripts) else []
        for pcm in script:
            yield TtsChunk(pcm=pcm)
        if self.index in self.owner.fails:
            raise RuntimeError("连接断了")

    async def close(self) -> None:
        self.gate.set()
        self.owner.closed.append(self.index)


def test_one_answer_opens_a_single_tts_task() -> None:
    """整段回答只开一条任务，三句话都送进同一条。"""
    tts = FakeTts()
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。第三句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    assert tts.opens == 1
    assert tts.pushes == [(1, "第一句。"), (1, "第二句。"), (1, "第三句。")]
    assert events[-1]["type"] == "turn_end"


def test_sentences_are_sent_while_the_model_is_still_talking() -> None:
    """声音要等到收尾才吐：这时 `ask` 还能跑完，说明模型没被声音卡住。"""
    tts = FakeTts()
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。第三句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=lambda event: None,
    )
    asyncio.run(asyncio.wait_for(orchestrator.ask("讲一下", 1), timeout=2))

    assert len(tts.pushes) == 3


def test_a_silent_start_replays_the_whole_answer_once() -> None:
    """第一句一个字都没出声：整段重来一次，老师听不到重复。"""
    tts = FakeTts(scripts=[[], [_PCM]], fails={1})
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    assert tts.opens == 2
    assert [text for index, text in tts.pushes if index == 2] == ["第一句。", "第二句。"]
    assert any(event["type"] == "audio" for event in events)
    assert not any(event["type"] == "notice" for event in events)


def test_a_sentence_that_never_reached_the_server_is_not_spoken_twice() -> None:
    """第一句推送时连接断了：重连后这句只许送到服务端一次。

    旧实现先把它记进「已说」再推送；推送失败后重连时「已说」整段重推、随后原动作
    又推一遍——老师听到开头这句念了两遍（预热连接被服务端掐掉时最容易碰上）。
    本用例必须能红。
    """
    tts = FakeTts(scripts=[[], [_PCM, _PCM]], drops={1})
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    assert tts.opens == 2
    assert tts.pushes == [(2, "第一句。"), (2, "第二句。")]
    audio = b"".join(event["pcm"] for event in events if event["type"] == "audio")
    assert audio == _PCM + _PCM, "重连后这两句只许各念一遍，不能重复"
    assert not any(event["type"] == "notice" for event in events)


def test_no_replay_once_the_teacher_has_heard_something() -> None:
    """已经出过声就不能整段重来，否则前面那半句会被念第二遍。"""
    tts = FakeTts(scripts=[[_PCM]], fails={1})
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    assert tts.opens == 1
    notices = [event["message"] for event in events if event["type"] == "notice"]
    assert notices == ["语音断了，后面只显示文字"]


def test_tts_dead_for_the_whole_turn_says_so_once_and_keeps_the_text() -> None:
    """合成端整个不可用：只提示一次，文字照常进字幕，这一轮不半路断掉。

    旧文案在这时说的是"后面的接着念"，可 give_up 之后一个音都不会有——
    老师听到的是静音加一句假话；而且每句话还会各自报一次。
    """
    tts = FakeTts(scripts=[[], []], fails={1, 2})
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    notices = [event["message"] for event in events if event["type"] == "notice"]
    assert notices == ["语音合成失败，这一轮只显示文字"]
    assert [event["text"] for event in events if event["type"] == "sentence"] == [
        "第一句。",
        "第二句。",
    ]
    assert not any(event["type"] == "audio" for event in events)
    assert events[-1]["type"] == "turn_end"


def test_normal_pauses_inside_the_answer_are_left_alone() -> None:
    """正常的换气、逗号停顿原样留着；只把首尾多余的空白收一收。"""
    silence = b"\x00\x00" * 9600     # 0.4 秒空白
    breath = b"\x00\x00" * 9600      # 句子中间 0.4 秒的正常停顿
    gap = b"\x00\x00" * 2400         # 句子之间 0.1 秒
    voice = b"\x10\x27" * 2400
    tts = FakeTts(scripts=[[silence, voice, gap, voice, breath, voice, silence]], gated=False)
    events: list[dict] = []

    async def scenario() -> None:
        speaking = _AnswerVoice(tts, 24000, events.append, 1)  # type: ignore[arg-type]
        await speaking.say("第一句。")
        await speaking.say("第二句。")
        await speaking.finish()

    asyncio.run(scenario())
    audio = b"".join(event["pcm"] for event in events if event["type"] == "audio")
    assert audio.startswith(b"\x00" * 5760)   # 开头 0.4 秒压到 0.12 秒
    assert gap in audio                       # 句子之间的停顿没被吃掉
    assert breath in audio                    # 0.4 秒的换气也不算「插的空白」
    assert not audio.endswith(silence)        # 结尾的空白也收了


def test_a_one_second_hole_between_sentences_is_squeezed() -> None:
    """服务端在两句之间插的 1 秒空白，压到 0.24 秒上下（±0.04 抖动），听起来才是一口气。"""
    voice = b"\x10\x27" * 2400
    hole = b"\x00\x00" * 24000       # 1 秒
    tts = FakeTts(scripts=[[voice, hole, voice]], gated=False)
    events: list[dict] = []

    async def scenario() -> None:
        speaking = _AnswerVoice(tts, 24000, events.append, 1)  # type: ignore[arg-type]
        await speaking.say("第一句。")
        await speaking.say("第二句。")
        await speaking.finish()

    asyncio.run(scenario())
    audio = b"".join(event["pcm"] for event in events if event["type"] == "audio")
    kept = len(audio) - 2 * len(voice)
    assert 0.19 <= kept / (24000 * 2) <= 0.29


class LazyTask:
    """真链路的样子：任务要先把第一句发出去、等它启动，这期间还读不到声音。"""

    def __init__(self) -> None:
        self.started = False

    async def push(self, text: str) -> None:
        await asyncio.sleep(0)  # 建连、等 task-started 都在这里让出控制权
        self.started = True

    async def finish(self) -> None:
        return None

    async def audio(self):
        if not self.started:
            return  # 任务还没建好，读到的是空连接
        yield TtsChunk(pcm=_PCM)

    async def close(self) -> None:
        return None


class LazyTts:
    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> LazyTask:
        return LazyTask()


def test_voice_is_collected_after_the_first_sentence_went_out() -> None:
    """任务还没建好就去收声音，会读到一条空连接、整段没声。"""
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=LazyTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("讲一下", 1))

    assert any(event["type"] == "audio" for event in events)


# ---------- 语气标签：剥掉再念，别进字幕和历史 ----------


def test_stripper_takes_the_tone_off_the_front() -> None:
    stripper = ToneStripper()
    assert stripper.feed("[鼓励]别灰心") == "别灰心"
    assert stripper.tone == "鼓励"
    assert stripper.feed("，思路没错！") == "，思路没错！"


def test_stripper_survives_the_stream_being_chopped_anywhere() -> None:
    """流式输出的切块位置不可控：标签被劈成几段也要剥得干净。"""
    stripper = ToneStripper()
    out = "".join(stripper.feed(piece) for piece in "[提醒]这页的易错点是符号。")
    assert out == "这页的易错点是符号。"
    assert stripper.tone == "提醒"


def test_stripper_accepts_full_width_brackets_and_leading_space() -> None:
    stripper = ToneStripper()
    assert stripper.feed(" ［思考］再想想") == "再想想"
    assert stripper.tone == "思考"


def test_stripper_passes_unknown_brackets_through() -> None:
    """认不出的开头标签原样念：宁可怪，不能吞老师的答案。"""
    stripper = ToneStripper()
    assert stripper.feed("[其他]正文") == "[其他]正文"
    assert stripper.tone is None


def test_stripper_gives_up_after_too_many_plain_chars() -> None:
    """开头攒够字数还没右括号，就当没有标签，攒下的全部放行。"""
    stripper = ToneStripper()
    assert stripper.feed("没有标签的回答") == ""
    out = stripper.feed("，继续说点更长的内容。")  # 累计超过上限，才肯放行
    assert out == "没有标签的回答，继续说点更长的内容。"
    assert stripper.tone is None
    assert stripper.flush() == ""


def test_stripper_flush_returns_unclosed_head_as_plain_text() -> None:
    """模型只吐了半个标签就断流：残留的原样交还，不吞字。"""
    stripper = ToneStripper()
    assert stripper.feed("[鼓") == ""
    assert stripper.flush() == "[鼓"


def test_tone_tag_never_reaches_subtitles_voice_or_history() -> None:
    tts = FakeTts()
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("[鼓励]别灰心，思路没错！差异是照见自己的明镜。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("他没答上来", 1))

    for event in events:
        if event["type"] == "answer_delta":
            assert "[" not in event["text"]
    spoken = "".join(text for _, text in tts.pushes)
    assert "[" not in spoken
    assert "鼓励" not in orchestrator.history[1]["content"]
    assert orchestrator.history[1]["content"].startswith("别灰心")


def test_tone_maps_to_tts_rate_and_pitch() -> None:
    """标签落到合成参数：鼓励这条任务的语速音高跟讲解不一样。"""
    plain, cheer = FakeTts(), FakeTts()
    for llm, tts in (
        (LongLlm("[讲解]极限描述变化趋势。"), plain),
        (LongLlm("[鼓励]别灰心，思路没错！"), cheer),
    ):
        orchestrator = Orchestrator(
            make_lesson(),
            Settings(mock=True),
            asr=None,  # type: ignore[arg-type]
            llm=llm,
            tts=tts,  # type: ignore[arg-type]
            emit=lambda event: None,
        )
        asyncio.run(orchestrator.ask("问", 1))

    assert plain.open_kwargs == [(1.00, 1.00)]
    assert cheer.open_kwargs == [(1.05, 1.12)]


def test_reconnect_keeps_the_tone() -> None:
    """断线重来那条任务也得带上语气：不带就退回 1.0/1.0，提醒不沉、语速白设。"""
    tts = FakeTts(scripts=[[], [_PCM]], fails={1})
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("[提醒]别急，先看清题意。"),
        tts=tts,  # type: ignore[arg-type]
        emit=lambda event: None,
    )
    asyncio.run(orchestrator.ask("问", 1))

    assert tts.opens == 2
    assert tts.open_kwargs == [(0.95, 0.90), (0.95, 0.90)]


def test_memory_edit_takes_effect_on_the_next_question(monkeypatch) -> None:
    """老师改完 记忆.md 不用换课重开：下一句读到的就是新档案。"""
    llm = RecordingLlm("好。")
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=llm,
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=lambda event: None,
    )
    orchestrator.memory = ""
    monkeypatch.setattr(
        orchestrator_module.agent_memory,
        "read_memory",
        lambda: "我是七年级语文老师",
    )
    asyncio.run(orchestrator.ask("问", 1))

    assert llm.messages is not None
    assert "我是七年级语文老师" in llm.messages[0]["content"]


def test_tone_event_is_emitted_for_the_face_layer() -> None:
    """表情层（鼓励→开心脸）下一轮接这个事件；标签本身已经剥干净。"""
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("[鼓励]别灰心！"),
        tts=FakeTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("他没答上来", 1))

    tones = [event for event in events if event["type"] == "tone"]
    assert len(tones) == 1
    assert tones[0]["tone"] == "鼓励"


def test_answer_without_tone_tag_stays_untouched() -> None:
    """没带标签的回答原样走：不能因为加了机制就把普通答案改坏。"""
    tts = FakeTts()
    events: list[dict] = []
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("极限描述变化趋势，越来越接近。"),
        tts=tts,  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator.ask("极限是什么？", 1))

    assert not any(event["type"] == "tone" for event in events)
    assert tts.open_kwargs == [(1.00, 1.00)]
    assert orchestrator.history[1]["content"] == "极限描述变化趋势，越来越接近。"


def test_unknown_page_says_so_instead_of_guessing() -> None:
    """页码没读到（没在放映、编辑页也取不到）：提示词明说不知道在哪页。

    旧版会打出「第 None 页」这种怪话，模型接着拿别的页瞎猜，答的和屏幕对不上。
    """
    orchestrator, _ = _build(LongLlm("好。"))
    prompt = orchestrator._messages("这页讲什么", None, [])[-1]["content"]
    assert "页码没读到" in prompt
    assert "None" not in prompt
    # 整轮走完也不炸
    events: list[dict] = []
    orchestrator2 = Orchestrator(
        make_lesson(),
        Settings(mock=True),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("第一句。第二句。"),
        tts=SilentTts(),  # type: ignore[arg-type]
        emit=events.append,
    )
    asyncio.run(orchestrator2.ask("这页讲什么", None))
    assert events[-1]["type"] == "turn_end"


# ---------- 回答风格：快速（现状）与深度（思考、放宽、翻资料） ----------


def test_the_prompt_carries_no_length_limit_for_either_style() -> None:
    """提示词里一条字数上限都没有（§3.0 数值收口）。

    管听感的那两个数字（首句 15、单句 25）已经搬进 SentenceBuffer：
    句子多长只归切句层管，提示词只管讲什么、能不能换说法。
    """
    fast, _ = _build(LongLlm("好。"))
    deep, _ = _build(LongLlm("好。"), answer_style="deep")
    for text in (system_prompt(), system_prompt(strict=True)):
        assert "第一句不超过 15 个字" not in text
        assert "一句别超过 25 字" not in text
        # 管内容多少的一律不许有：开头那句别再给回答封顶
        assert "回答要口语化、短" not in text
        assert "凑字数" not in text and "要短" not in text.split("硬约束")[0]
    assert "120" not in fast._messages("问", 1, [])[0]["content"]
    assert "250" not in deep._messages("问", 1, [])[0]["content"]


def test_deep_style_keeps_the_tail_the_fast_cap_would_cut() -> None:
    """短回答两档都完整念完，不再因为旧 120/250 档位吞尾巴。"""
    text = "".join(f"这是第{i}句测试用的句子。" for i in range(1, 11))
    text += "最后这句故意不带句号结尾的十七个字哦"
    ends: dict[str, dict] = {}
    for style in ("fast", "deep"):
        events: list[dict] = []
        tts = FakeTts()
        orchestrator = Orchestrator(
            make_lesson(),
            Settings(mock=True, answer_style=style),
            asr=None,  # type: ignore[arg-type]
            llm=LongLlm(text),
            tts=tts,  # type: ignore[arg-type]
            emit=events.append,
        )
        asyncio.run(orchestrator.ask("问", 1))
        ends[style] = events[-1]

    assert ends["fast"]["truncated"] is False
    assert ends["deep"]["truncated"] is False
    assert "最后这句故意不带句号结尾的十七个字哦" in ends["fast"]["spoken"]
    assert "最后这句故意不带句号结尾的十七个字哦" in ends["deep"]["spoken"]


def test_deep_style_no_longer_searches_when_the_whole_deck_is_present() -> None:
    """两档都每轮捞证据，和全文是否在 system 无关。"""
    fast, _ = _build(LongLlm("好。"))
    deep, _ = _build(LongLlm("好。"), answer_style="deep")
    fast_calls = _spy_search(fast)
    deep_calls = _spy_search(deep)
    asyncio.run(fast.ask("这个题我不会", 1))
    asyncio.run(deep.ask("这个题我不会", 1))
    assert fast_calls == ["这个题我不会"]
    assert deep_calls == ["这个题我不会"]


def test_speech_rate_scales_the_tone() -> None:
    """设置里的语速滑杆是全局基准：鼓励档在基准上再快一点。"""
    tts = FakeTts()
    orchestrator = Orchestrator(
        make_lesson(),
        Settings(mock=True, speech_rate=1.1),
        asr=None,  # type: ignore[arg-type]
        llm=LongLlm("[鼓励]别灰心！"),
        tts=tts,  # type: ignore[arg-type]
        emit=lambda event: None,
    )
    asyncio.run(orchestrator.ask("问", 1))
    assert tts.open_kwargs == [(round(1.05 * 1.1, 2), 1.12)]


def test_warmup_uses_exactly_the_same_system_as_a_real_question() -> None:
    """预热必须跟真提问共用同一段 system。

    差一个字就等于换了一套提示词：服务端认不出这是"刚读过的那份"，
    又从头读一遍——预热不但白做，还多花一次长上下文的钱。
    """
    lesson = make_lesson_with({"教参.md": "愿景是精神动力之源。"})
    orchestrator, _ = _build(EmptyLlm(), lesson)
    real = orchestrator._messages("这页讲什么", 1, [])
    warm = orchestrator.warmup_messages()

    assert warm[0] == real[0]
    assert warm[0]["content"].strip()
    assert len(warm) == 2


# ---------- 没有课件：按问题从资料里现捞 ----------


def make_lesson_without_a_deck(body: str, *, root: str = ".") -> Lesson:
    """这一课没有课本，只有一堆资料（老师只拖了资料，或那本书太大被挡了）。"""
    chunks = [
        ChunkRecord(id=index, page=None, source="教材.md", text=piece,
                    heading="极限", kind="supplement")
        for index, piece in enumerate(_split_text(body), start=1)
    ]
    return Lesson(
        lesson_id="nodeck",
        title="没有课件的课",
        root=root,
        pdf_path=None,
        mode="text",
        slides=[],
        chunks=chunks,
        sources=[{"name": "教材.md", "type": "md", "role": "supplement"}],
    )


def test_without_a_deck_the_question_searches_the_material() -> None:
    """没课件不等于没依据：这一问捞到的段落要进提示词。"""
    lesson = make_lesson_without_a_deck(
        "".join(f"第{index}段讲别的事。" for index in range(200)) + "极限的定义是趋近而不等于。"
    )
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, lesson)
    asyncio.run(orchestrator.ask("极限的定义是什么", None))

    assert llm.messages is not None
    prompt = llm.messages[-1]["content"]
    assert "【材料摘录】" in prompt
    assert "现在这份没有页码可跟" in prompt
    assert "趋近而不等于" in prompt


def test_without_a_deck_the_spoken_answer_never_mentions_a_page() -> None:
    """没有屏幕可对号：提示词里要禁止它提页码。"""
    lesson = make_lesson_without_a_deck("极限的定义是趋近而不等于。")
    orchestrator, _ = _build(LongLlm("好。"), lesson)
    prompt = orchestrator._messages("讲一下极限", 3, [])[-1]["content"]
    assert "别猜页码" in prompt
    assert "第 3 页" not in prompt


# ---------- 四类云端失败：四句不同的话 ----------


class _FailingLlm:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def stream(self, messages, *, max_tokens: int = 300):
        del messages, max_tokens
        raise self.exc


@pytest.mark.parametrize("kind", ["quota", "auth", "network", "timeout"])
def test_each_cloud_failure_kind_gets_its_own_next_step(kind: str) -> None:
    orchestrator, events = _build(_FailingLlm(ProviderError("boom", kind=kind)))
    asyncio.run(orchestrator.ask("这页讲什么", 1))
    error = next(event for event in events if event["type"] == "error")
    assert error["kind"] == kind
    assert error["message"] == turn_error_hint(
        kind, platform(orchestrator.settings.brain_platform).name
    )


def test_four_cloud_failure_kinds_do_not_share_one_sentence() -> None:
    messages = {
        kind: turn_error_hint(kind, "测试平台")
        for kind in ("quota", "auth", "network", "timeout")
    }
    assert len(set(messages.values())) == 4


def test_an_unknown_failure_still_uses_the_generic_sentence() -> None:
    orchestrator, events = _build(_FailingLlm(ProviderError("boom")))
    asyncio.run(orchestrator.ask("这页讲什么", 1))
    error = next(event for event in events if event["type"] == "error")
    # 通用句打底，后面原样带上错误片段，方便老师转给技术支持。
    assert error["message"].startswith(GENERIC_TURN_ERROR)
    assert "boom" in error["message"]


# ---------- 问句里的“第 N 页”现取 ----------


def _two_page_lesson() -> Lesson:
    return Lesson(
        lesson_id="two",
        title="两页课",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[
            SlideRecord(index=1, title="第一页", text="第一页讲极限的直观定义。"),
            SlideRecord(index=2, title="第二页", text="这一页讲求极限的方法。"),
        ],
        chunks=[
            ChunkRecord(id=1, page=1, source="第 1 张", text="第一页讲极限的直观定义。"),
            ChunkRecord(id=2, page=2, source="第 2 张", text="这一页讲求极限的方法。"),
        ],
        sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
    )


def test_a_question_about_page_two_fetches_page_two_on_screen_page_one() -> None:
    """嘴上说第 2 页、屏幕停在第 1 页：送进模型的必须是第 2 页原文。"""
    llm = RecordingLlm("第二页讲的是求极限的方法。")
    orchestrator, _ = _build(llm, _two_page_lesson())
    asyncio.run(orchestrator.ask("第 2 页讲什么？", 1))

    assert llm.messages is not None
    prompt = llm.messages[-1]["content"]
    assert "【指定页】老师问的是第 2 页（屏幕现在停在第 1 页）" in prompt
    assert "这一页讲求极限的方法。" in prompt


def test_a_chinese_page_number_in_the_question_is_understood() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, _two_page_lesson())
    asyncio.run(orchestrator.ask("第二页讲什么？", 1))
    assert llm.messages is not None
    assert "老师问的是第 2 页" in llm.messages[-1]["content"]


def test_asking_a_page_without_a_deck_says_there_is_no_deck() -> None:
    """文件没拆出页时问第 N 页：明说还没有能翻页的文件，不许空贴原文。"""
    lesson = _two_page_lesson()
    lesson.slides = []
    lesson.chunks = []
    llm = RecordingLlm("不该被叫到")
    orchestrator, events = _build(llm, lesson)
    asyncio.run(orchestrator.ask("第 2 页讲什么？", None))

    assert events[-1]["answer"] == "还没有能翻页的文件，翻不到第 2 页。"
    assert llm.messages is None


def test_asking_a_page_beyond_the_deck_says_it_does_not_exist() -> None:
    """两页课件问第 3 页：明说一共几页，不许拿屏幕那页顶。"""
    llm = RecordingLlm("不该被叫到")
    orchestrator, events = _build(llm, _two_page_lesson())
    asyncio.run(orchestrator.ask("第 3 页讲什么？", 1))

    end = events[-1]
    assert end["type"] == "turn_end"
    assert end["answer"] == "这份文件一共 2 页，第 3 页不存在。"
    assert llm.messages is None, "越界时不该把别页原文送进模型"


def test_asking_page_zero_says_it_does_not_exist() -> None:
    llm = RecordingLlm("不该被叫到")
    orchestrator, events = _build(llm, _two_page_lesson())
    asyncio.run(orchestrator.ask("第 0 页讲什么？", 1))

    assert events[-1]["answer"] == "这份文件一共 2 页，第 0 页不存在。"
    assert llm.messages is None


def test_asking_an_empty_page_says_it_has_no_content() -> None:
    lesson = _two_page_lesson()
    lesson.slides[1].text = ""
    lesson.slides[1].title = ""
    llm = RecordingLlm("不该被叫到")
    orchestrator, events = _build(llm, lesson)
    asyncio.run(orchestrator.ask("第 2 页讲什么？", 1))

    assert events[-1]["answer"] == "这份文件一共 2 页，第 2 页没有内容。"
    assert llm.messages is None


class _HangingTask:
    def __init__(self, owner: _HangingTts) -> None:
        self.owner = owner

    async def push(self, text: str) -> None:
        self.owner.started.set()
        await asyncio.Event().wait()

    async def finish(self) -> None:
        return None

    async def audio(self):
        if False:
            yield TtsChunk(pcm=b"")

    async def close(self) -> None:
        self.owner.closed = True


class _HangingTts:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = False

    def open(self, *, rate: float = 1.0, pitch: float = 1.0) -> _HangingTask:
        return _HangingTask(self)


def test_interrupting_a_fixed_line_closes_its_tts_task() -> None:
    """打断固定台词（如"第 N 页不存在"）要关掉半截合成任务，别污染下一条声音（D7）。"""

    async def scenario() -> _HangingTts:
        tts = _HangingTts()
        orchestrator = Orchestrator(
            _two_page_lesson(), Settings(mock=True), asr=None,  # type: ignore[arg-type]
            llm=RecordingLlm("不该被叫到"), tts=tts,  # type: ignore[arg-type]
            emit=lambda _event: None,
        )
        turn = asyncio.create_task(orchestrator.ask("第 9 页讲什么？", 1))
        await asyncio.wait_for(tts.started.wait(), timeout=2.0)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        return tts

    tts = asyncio.run(scenario())
    assert tts.closed is True


class _UnknownFailingLlm:
    def stream(self, messages, *, max_tokens: int = 300):
        async def gen():
            if False:
                yield ""
            raise ProviderError(
                turn_error_hint("unknown", "对话模型", "gateway exploded"),
                kind="unknown",
            )

        return gen()


def test_unknown_error_detail_is_not_wrapped_twice() -> None:
    """服务商层已把错误片段拼进句子：orchestrator 别再套一层"错误片段"（D16）。"""
    orchestrator, events = _build(_UnknownFailingLlm(), _two_page_lesson())
    asyncio.run(orchestrator.ask("随便问问", 1))

    error = next(e for e in events if e.get("type") == "error")["message"]
    assert "gateway exploded" in error
    assert error.count("（错误片段：") == 1


# ---------- 带正文的媒体/图表页：也要先明说 ----------


def _media_lesson(**slide_kwargs) -> Lesson:
    return Lesson(
        lesson_id="media",
        title="媒体页",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[
            SlideRecord(
                index=1, title="媒体页", text="正文先讲概念。", **slide_kwargs
            )
        ],
        chunks=[ChunkRecord(id=1, page=1, source="第 1 张", text="正文先讲概念。")],
        sources=[{"name": "课件.pptx", "type": "pptx", "role": "main"}],
    )


def test_a_media_page_with_body_text_still_says_the_picture_is_missing() -> None:
    orchestrator, events = _build(
        LongLlm("按文字讲。"), _media_lesson(has_media=True, image_status="pending")
    )
    asyncio.run(orchestrator.ask("这页讲什么", 1))
    deltas = [event["text"] for event in events if event["type"] == "answer_delta"]
    assert deltas[0] == "这页里的图/视频我没看到，只能按页面文字说。"
    assert events[-1]["media_unavailable"] is True


def test_a_chart_page_with_body_text_still_says_the_chart_is_missing() -> None:
    orchestrator, events = _build(
        LongLlm("按文字讲。"), _media_lesson(has_chart=True, image_status="none")
    )
    asyncio.run(orchestrator.ask("这页讲什么", 1))
    deltas = [event["text"] for event in events if event["type"] == "answer_delta"]
    assert deltas[0] == "这页里的图/视频我没看到，只能按页面文字说。"
    assert events[-1]["media_unavailable"] is True


def test_a_picture_only_page_without_media_flags_says_cannot_see() -> None:
    """纯图片页没有 has_media/has_chart 也要明说看不到，不能拿空白页硬编。"""
    lesson = _media_lesson(image_status="pending")
    lesson.slides[0].text = ""
    lesson.slides[0].title = ""
    llm = RecordingLlm("不该被叫到")
    orchestrator, events = _build(llm, lesson)
    asyncio.run(orchestrator.ask("这页讲什么", 1))

    assert events[-1]["answer"] == "这页只有画面，我看不到。"
    assert events[-1]["media_unavailable"] is True
    assert llm.messages is None


def test_a_media_page_that_was_read_does_not_claim_it_cannot_see() -> None:
    lesson = _media_lesson(has_media=True, image_status="ready", image_text="图里是三条曲线。")
    orchestrator, events = _build(LongLlm("按图讲。"), lesson)
    asyncio.run(orchestrator.ask("这页讲什么", 1))
    assert not any(
        event["type"] == "answer_delta" and event["text"].startswith("这页里的图")
        for event in events
    )
    assert events[-1]["media_unavailable"] is False


# ---------- 串讲：整份材料按顺序讲（OPT-2026-11-10 §3.2） ----------


def make_lecture_lesson(pieces: int = 8, size: int = 900) -> Lesson:
    """一页课件 + 一份按 900 字切开的资料，块上带文件名（串讲靠文件名认领）。"""
    chunks = [
        ChunkRecord(
            id=1, page=1, source="主课件第 1 张", text="屏幕上的话。",
            heading="第一页", file="课件.pptx",
        )
    ]
    for index in range(pieces):
        chunks.append(
            ChunkRecord(
                id=len(chunks) + 1,
                page=None,
                source="书.md",
                text=f"第{index + 1}段" + "内容" * (size // 2),
                heading=f"第{index + 1}章",
                file="书.md",
            )
        )
    return Lesson(
        lesson_id="lecture",
        title="有书",
        root=".",
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=1, title="第一页", text="屏幕上的话。")],
        chunks=chunks,
        sources=[
            {"name": "课件.pptx", "type": "pptx", "role": "main"},
            {"name": "书.md", "type": "md", "role": "supplement"},
        ],
    )


@pytest.mark.parametrize(
    ("question", "asked", "expected"),
    [
        ("串讲一下这份资料", None, True),
        ("帮我整体讲讲这本书", None, True),
        ("从头串讲一遍", None, True),
        # “接着讲”这类词不再单独算串讲：先得有一场串讲在进行中（见下一条用例）。
        ("接着讲", None, False),
        ("往下讲", None, False),
        ("讲讲这道题", None, False),
        ("这个词什么意思", None, False),
        ("讲讲这一页", None, False),
        ("这段讲讲", None, False),
        ("第五页讲什么", 5, False),
        ("讲讲这个", None, False),
    ],
)
def test_lecture_intent_never_swallows_a_single_point_question(
    question: str, asked: int | None, expected: bool
) -> None:
    """误判会让老师问一句这道题、它却从第 1 段开始念整本书：宁可漏判。"""
    assert _wants_lecture(question, asked) is expected


@pytest.mark.parametrize("question", ["接着讲", "往下讲", "继续讲", "继续刚才的内容"])
def test_continue_words_need_a_lecture_in_progress(question: str) -> None:
    """没有串讲在进行时，这几个词是“顺着刚才那句说”，不是“从第 1 段念整本”。"""
    assert _wants_lecture(question, None) is False
    assert _wants_lecture(question, None, resumable=True) is True


def test_continue_words_do_not_start_a_lecture_after_a_normal_question() -> None:
    """复核的复现路径：先问一句普通题，再说“往下讲”——不许从第 1 段开始念整本。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("这道题怎么做", 1))

    asyncio.run(orchestrator.ask("往下讲", 1))

    assert "【讲授任务】" not in llm.messages[-1]["content"]
    assert orchestrator._lecture_cursor == {}


def test_continue_words_keep_moving_forward_inside_a_lecture() -> None:
    """串讲进行中说“往下讲”，要接着下一块，不许从头再念。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    first_cursor = orchestrator._lecture_cursor["书.md"]

    asyncio.run(orchestrator.ask("往下讲", 1))

    prompt = llm.messages[-1]["content"]
    assert f"第 {first_cursor + 1}–" in prompt
    assert "第1段" not in prompt


def test_a_finished_lecture_drops_its_cursor_and_continuing_starts_over() -> None:
    """讲完把游标键清掉；再说“继续”应当是从头再讲，不是再回一句“已经讲完了”。"""
    llm = RecordingLlm("好。")
    orchestrator, events = _build(llm, make_lecture_lesson(pieces=2, size=200))
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    asyncio.run(orchestrator.ask("接着讲", 1))
    assert "从头讲到尾" in events[-1]["answer"]
    assert orchestrator._lecture_cursor == {}

    llm.messages = None
    asyncio.run(orchestrator.ask("继续", 1))

    assert llm.messages is not None
    assert "第 1–" in llm.messages[-1]["content"]
    assert "第1段" in llm.messages[-1]["content"]


def test_lecture_slice_walks_in_document_order_within_budget() -> None:
    lesson = make_lecture_lesson(pieces=8)
    picked, next_cursor, total = _lecture_slice(lesson.chunks, "书.md", 0)

    assert total == 8
    assert next_cursor > 0
    assert sum(len(chunk.text) for chunk in picked) < LECTURE_BUDGET + 900
    assert [chunk.heading for chunk in picked] == [
        f"第{index}章" for index in range(1, next_cursor + 1)
    ]


def test_lecture_skips_retrieval_and_tells_the_model_which_part_to_talk() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))

    prompt = llm.messages[-1]["content"]
    assert "【讲授任务】" in prompt
    assert "第 1–" in prompt
    assert "第1段" in prompt
    # 串讲不讲页码：这一轮讲的是整段内容，说“第几页”会把模型带回某一页
    assert "【当前页】" not in prompt
    assert orchestrator._lecture_cursor["书.md"] > 0


def test_lecture_continues_where_it_stopped_instead_of_restarting() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    first_prompt = llm.messages[-1]["content"]
    first_cursor = orchestrator._lecture_cursor["书.md"]

    asyncio.run(orchestrator.ask("接着讲", 1))
    second_prompt = llm.messages[-1]["content"]

    assert f"第 {first_cursor + 1}–" in second_prompt
    assert "第1段" not in second_prompt
    assert first_prompt != second_prompt


def test_lecture_restarts_from_the_top_when_asked_to() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    asyncio.run(orchestrator.ask("从头串讲一遍", 1))

    prompt = llm.messages[-1]["content"]
    assert "第 1–" in prompt
    assert "第1段" in prompt


def test_switching_the_current_file_drops_the_lecture_position() -> None:
    """换当前文件＝换一本书：不把上一本书的段号带过来。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    assert orchestrator._lecture_cursor

    orchestrator.set_focus("课件.pptx")
    assert orchestrator._lecture_cursor == {}

    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    assert "第 1–" in llm.messages[-1]["content"]


def test_finished_lecture_says_so_instead_of_calling_the_model() -> None:
    llm = RecordingLlm("好。")
    orchestrator, events = _build(llm, make_lecture_lesson(pieces=3, size=200))
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    llm.messages = None
    asyncio.run(orchestrator.ask("接着讲", 1))

    assert "从头讲到尾" in events[-1]["answer"]
    assert events[-1]["type"] == "turn_end"
    assert llm.messages is None  # 讲完了就不再花一次模型调用


def test_saying_yes_to_the_restart_offer_starts_over_from_the_top() -> None:
    """它问“要我从头再讲一遍吗？”，老师回“好”——这句问出去必须有人接。"""
    llm = RecordingLlm("好。")
    orchestrator, events = _build(llm, make_lecture_lesson(pieces=2, size=200))
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    asyncio.run(orchestrator.ask("接着讲", 1))
    assert "从头再讲一遍" in events[-1]["answer"]

    llm.messages = None
    asyncio.run(orchestrator.ask("好", 1))
    assert llm.messages is not None
    assert "第 1–" in llm.messages[-1]["content"]
    assert "第1段" in llm.messages[-1]["content"]


def test_strict_lecture_keeps_the_quotes_and_drops_the_examples() -> None:
    """公开课串讲按原文讲：整句照引可以，材料外的例子一句都不许举。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson(), strict_grounding=True)
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))

    prompt = llm.messages[-1]["content"]
    assert "可以整句照引" in prompt
    assert "不许拿材料外的例子" in prompt
    assert "举一个学生听得懂的例子" not in prompt
    assert "用你自己的话讲" not in prompt


def test_open_lecture_paraphrases_and_gives_an_example() -> None:
    """日常档串讲要像人在讲：换成自己的话，举一个学生听得懂的例子。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))

    prompt = llm.messages[-1]["content"]
    assert "用你自己的话讲" in prompt
    assert "举一个学生听得懂的例子" in prompt
    assert "不许拿材料外的例子" not in prompt


def test_a_normal_question_does_not_trigger_a_lecture() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("这道题怎么做", 1))

    assert "【讲授任务】" not in llm.messages[-1]["content"]
    assert orchestrator._lecture_cursor == {}


# ---------- 打断接续（OPT-2026-11-10 §3.3） ----------


class HangingLlm:
    """先说一句，然后挂住：模拟“讲到一半被打断”。"""

    def __init__(self) -> None:
        self.messages = None

    def stream(self, messages, *, max_tokens: int = 300):
        self.messages = messages

        async def gen():
            yield "[讲解]第一句话说完了。"
            await asyncio.sleep(10)
            yield "第二句本来还要接着说的。"

        return gen()


def _run_until_first_sentence(orchestrator: Orchestrator, events: list[dict],
                             question: str, reason: str) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(
            orchestrator.ask(question, 1, cancel_reason=lambda: reason)
        )
        for _ in range(200):
            await asyncio.sleep(0.005)
            if any(event["type"] == "sentence" for event in events):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_microphone_interrupt_keeps_the_half_answer_in_history() -> None:
    """被打断时已经说出口的那半截要留下来，下一句“接着讲”才接得上。"""
    llm = HangingLlm()
    orchestrator, events = _build(llm, make_lecture_lesson())
    _run_until_first_sentence(orchestrator, events, "讲讲这本书的第一章", "interrupt")

    assert [item["role"] for item in orchestrator.history] == ["user", "assistant"]
    assert orchestrator.history[0]["content"] == "讲讲这本书的第一章"
    assert "第一句话说完了" in orchestrator.history[1]["content"]
    assert orchestrator.history[1]["content"].endswith("（说到这里被打断了）")


def test_forget_does_not_keep_the_half_answer() -> None:
    """“重来”随后会换新对象：这半截一律不写，免得跟着旧记录赖进新的一课。"""
    llm = HangingLlm()
    orchestrator, events = _build(llm, make_lecture_lesson())
    _run_until_first_sentence(orchestrator, events, "讲讲这本书的第一章", "forget")

    assert orchestrator.history == []


def test_continue_after_an_interrupt_tells_it_exactly_where_to_resume() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.history = [
        {"role": "user", "content": "讲讲第一章"},
        {"role": "assistant", "content": "第一章讲极限。下面我们看定义。（说到这里被打断了）"},
    ]
    asyncio.run(orchestrator.ask("继续", 1))

    prompt = llm.messages[-1]["content"]
    assert "【接着上一轮】" in prompt
    assert "下面我们看定义" in prompt
    assert "别重讲大意" in prompt


def test_a_normal_question_ignores_the_interrupt_marker() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.history = [
        {"role": "user", "content": "讲讲第一章"},
        {"role": "assistant", "content": "第一章讲极限。（说到这里被打断了）"},
    ]
    asyncio.run(orchestrator.ask("这道题怎么做", 1))

    assert "【接着上一轮】" not in llm.messages[-1]["content"]


def test_interrupted_lecture_does_not_advance_the_cursor() -> None:
    """讲到一半被打断：游标不许前进，否则中间那半块永远丢了。"""
    llm = HangingLlm()
    orchestrator, events = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    _run_until_first_sentence(orchestrator, events, "串讲一下这份资料", "interrupt")

    assert orchestrator._lecture_cursor == {}
    assert orchestrator._interrupted_lecture is True


def test_continue_after_an_interrupted_lecture_replays_the_same_block() -> None:
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    orchestrator._interrupted_lecture = True
    orchestrator.history = [
        {"role": "user", "content": "串讲一下这份资料"},
        {"role": "assistant", "content": "第1段讲的是……（说到这里被打断了）"},
    ]
    asyncio.run(orchestrator.ask("接着讲", 1))

    prompt = llm.messages[-1]["content"]
    assert "第 1–" in prompt  # 还是同一块，没有跳到下一块
    assert "【接着上一轮】" in prompt


def test_continue_after_a_normal_interrupt_does_not_start_a_lecture() -> None:
    """上一轮只是普通回答被打断：这句“接着讲”接的是那句话，不是整本书。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    orchestrator._interrupted_lecture = False
    orchestrator.history = [
        {"role": "user", "content": "这道题怎么做"},
        {"role": "assistant", "content": "先看题目条件。（说到这里被打断了）"},
    ]
    asyncio.run(orchestrator.ask("接着讲", 1))

    prompt = llm.messages[-1]["content"]
    assert "【讲授任务】" not in prompt
    assert "【接着上一轮】" in prompt


class ExplodingLlm:
    """响一声就断：模拟串讲途中模型报错。"""

    def stream(self, messages, *, max_tokens: int = 300):
        del messages, max_tokens

        async def gen():
            yield "[讲解]先看第一段"
            raise RuntimeError("模型断了")

        return gen()


def test_a_failed_lecture_never_moves_the_cursor() -> None:
    """串讲中途报错：待提交的游标必须作废，否则下一句无关的话会把它写成“已讲完”。"""
    llm = ExplodingLlm()
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))

    assert orchestrator._pending_lecture is None
    assert orchestrator._lecture_cursor == {}

    orchestrator.llm = RecordingLlm("好。")  # type: ignore[assignment]
    asyncio.run(orchestrator.ask("今天天气怎么样", 1))
    assert orchestrator._lecture_cursor == {}, "第 1–N 段被一次失败永久跳过了"


def test_bare_continue_feeds_the_next_block_during_a_lecture() -> None:
    """用户原话“继续刚才的内容”：串讲进行中，裸“继续”也得接着取块，不许掉回检索。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("串讲一下这份资料", 1))
    first = orchestrator._lecture_cursor["书.md"]
    assert first > 0

    asyncio.run(orchestrator.ask("继续刚才的内容", 1))

    prompt = llm.messages[-1]["content"]
    assert "【讲授任务】" in prompt
    assert orchestrator._lecture_cursor["书.md"] > first


def test_bare_continue_without_a_lecture_stays_a_normal_question() -> None:
    """没在串讲时，“继续”接的是刚才那句回答，不能突然从第 1 段念整本书。"""
    llm = RecordingLlm("好。")
    orchestrator, _ = _build(llm, make_lecture_lesson())
    orchestrator.set_focus("书.md")
    asyncio.run(orchestrator.ask("继续", 1))

    assert "【讲授任务】" not in llm.messages[-1]["content"]
    assert orchestrator._lecture_cursor == {}


def test_the_pause_tier_belongs_to_the_sentence_that_just_ended() -> None:
    """档位要错开一位：空白属于刚说完那句。拆掉换挡，换段的长气口就落到下一句身上。"""
    voice = _AnswerVoice(SilentTts(), 16000, lambda event: None, 1)  # type: ignore[arg-type]
    asyncio.run(voice.say("第一章 极限\n"))
    asyncio.run(voice.say("我们先看定义。"))

    assert 0.37 <= voice.pause_keep_s <= 0.47


# ---------- 声音节奏：停顿分档（OPT-2026-11-10 §3.4） ----------


def test_pause_tiers_keep_a_paragraph_longer_than_a_sentence() -> None:
    from digital_human.orchestrator import _pause_keep

    paragraph = [_pause_keep("第一章 极限\n") for _ in range(20)]
    sentence = [_pause_keep("我们先看定义。") for _ in range(20)]
    soft = [_pause_keep("这一步先把增量写出来") for _ in range(20)]

    assert all(0.37 <= value <= 0.47 for value in paragraph)
    assert all(0.19 <= value <= 0.29 for value in sentence)
    assert all(0.11 <= value <= 0.21 for value in soft)
    assert min(paragraph) > max(sentence) > min(soft)


def test_pause_jitters_instead_of_clicking_like_a_metronome() -> None:
    from digital_human.orchestrator import _pause_keep

    values = {round(_pause_keep("同一句话。"), 6) for _ in range(30)}
    assert len(values) > 1


def test_sentence_buffer_keeps_the_newline_that_marks_a_paragraph() -> None:
    """换行是「换段」的信号，剥掉它声音层就分不出标题和正文。"""
    buffer = SentenceBuffer()
    pieces = buffer.push("第一章 极限\n我们先看定义。")
    assert pieces[0][0].endswith("\n")
    assert pieces[1][0] == "我们先看定义。"


def test_a_long_gap_is_trimmed_to_that_sentence_tier() -> None:
    """服务端的 1 秒空白按这一句的档位收：换段留 0.42 秒，普通句末 0.24 秒。"""
    for keep, low, high in ((0.42, 0.37, 0.47), (0.24, 0.19, 0.29)):
        events: list[dict] = []
        voice = _AnswerVoice(SilentTts(), 16000, events.append, 1)  # type: ignore[arg-type]
        voice.head = False          # 已经开口了，走的是句间停顿那条路
        voice.pause_keep_s = keep
        voice._hold_pause(b"\x00\x00" * 16000)  # 1 秒静音
        voice._flush_pause()

        seconds = len(events[-1]["pcm"]) / (16000 * 2)
        assert low <= seconds <= high


class CutOffLlm(LongLlm):
    """撞到生成长度上限的模型：流正常结束，但 finish_reason 是 length。"""

    finish_reason = "length"


def test_a_cut_off_answer_can_be_resumed_with_continue() -> None:
    """被上限砍断的回答也挂上打断记号：下一句「接着讲」才接得上，不会从头再来（审查问题 23）。"""
    orchestrator, events = _build(CutOffLlm("第一句讲完了。第二句讲了一半"))
    asyncio.run(orchestrator.ask("讲讲这个概念", 1))

    assert events[-1]["truncated"] is True
    assert orchestrator.history[-1]["content"].endswith("（说到这里被打断了）")
    resume = orchestrator_module._resume_point("接着讲", orchestrator.history)
    assert resume is not None and "第二句讲了一半" in resume


# ---------- 切到 Word / 网页后问「第 N 页」：块号不是页码（审查问题 3） ----------


def _docx_like_lesson() -> Lesson:
    """一份按章节切开的教案：三块，kind=docx，没有真页码。"""
    return Lesson(
        lesson_id="docx", title="教案", root=".", pdf_path=None, mode="text",
        slides=[
            SlideRecord(index=1, title="教学目标", text="理解极限的定义。", kind="docx"),
            SlideRecord(index=2, title="教学重点", text="极限的思想方法。", kind="docx"),
            SlideRecord(index=3, title="例题", text="求下列函数的极限。", kind="docx"),
        ],
        chunks=[
            ChunkRecord(id=3, page=3, source="教案 例题", text="求下列函数的极限。",
                        heading="例题", file="教案.docx"),
        ],
        sources=[{"name": "教案.docx", "type": "docx", "role": "main"}],
    )


def test_only_decks_and_pdfs_have_real_pages() -> None:
    assert make_lesson().has_real_pages is True
    assert _docx_like_lesson().has_real_pages is False
    slides, chunks, sources = make_lesson().slides, make_lesson().chunks, make_lesson().sources
    mixed = Lesson(lesson_id="m", title="t", root=".", pdf_path=None, mode="text",
                   slides=slides + _docx_like_lesson().slides, chunks=chunks, sources=sources)
    assert mixed.has_real_pages is False, "有一块不是真页，整份就不能当有页码"


def test_asking_page_n_of_a_docx_does_not_paste_block_n_as_the_page() -> None:
    """老师问「第 3 页」：以前把第 3 块当「第 3 页原文」贴进去，一本正经讲错页。"""
    orchestrator, _events = _build(LongLlm("答"), _docx_like_lesson())
    user = orchestrator._messages("第 3 页的例题怎么讲", None, [], asked=3)[-1]["content"]

    assert "下面贴的是第 3 页原文" not in user
    assert "没有真页码" in user
    assert "别拿第 3 块当第 3 页" in user


def test_asking_page_n_of_a_deck_still_pastes_the_page() -> None:
    """真页码的课件照旧：该贴第 N 页原文就贴。"""
    orchestrator, _events = _build(LongLlm("答"))
    user = orchestrator._messages("第 1 页讲什么", None, [], asked=1)[-1]["content"]
    assert "下面贴的是第 1 页原文" in user


# ---------- 切块按 20 毫秒一帧判静音，不按单个采样点（2026-12-22 卡死根因） ----------


def test_a_clean_tone_is_not_chopped_at_every_zero_crossing() -> None:
    """按单个采样点判静音，1 秒 220Hz 语音会被切成 440 块（每块 2 毫秒）。

    按 20 毫秒一帧看整帧音量，整段只该出一块。旧实现这里会红（440 块）。
    """
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    t = np.arange(sr, dtype=np.float32) / sr
    tone = (3000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16).tobytes()
    events: list[dict] = []
    voice = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]

    voice._feed(tone)

    audio = [event for event in events if event.get("type") == "audio"]
    assert len(audio) == 1, f"1 秒语音被切成了 {len(audio)} 块"
    assert audio[0]["pcm"] == tone


def test_a_short_gap_inside_a_sentence_is_merged_into_speech() -> None:
    """短于 0.2 秒的字间空隙并回语音，不许当成停顿拆成独立块。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    voice = np.full(2400, 10000, dtype=np.int16).tobytes()   # 0.1 秒
    gap = bytes(4800)                                        # 0.1 秒安静
    second = np.full(2400, 10000, dtype=np.int16).tobytes()
    events: list[dict] = []
    speaking = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]
    speaking.head = False

    for chunk in (voice, gap, second):
        speaking._feed(chunk)

    audio = [event["pcm"] for event in events if event.get("type") == "audio"]
    assert len(audio) == 2, f"短空隙被拆开了：{len(audio)} 块"
    assert b"".join(audio) == voice + gap + second


def test_the_pause_threshold_is_two_hundred_ms() -> None:
    """0.2 秒是分界：0.18 秒当字间空隙并回语音（2 块）；0.20 秒才算停顿（3 块）。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    voice = np.full(2400, 10000, dtype=np.int16).tobytes()
    second = np.full(2400, 10000, dtype=np.int16).tobytes()

    def run(gap_bytes: int) -> list[bytes]:
        events: list[dict] = []
        speaking = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]
        speaking.head = False
        speaking.pause_keep_s = 0.24
        for chunk in (voice, bytes(gap_bytes), second):
            speaking._feed(chunk)
        return [event["pcm"] for event in events if event.get("type") == "audio"]

    short = run(8640)       # 9 帧 = 0.18 秒：并回语音
    assert len(short) == 2, f"0.18 秒的空隙不该算停顿：{len(short)} 块"
    assert b"".join(short) == voice + bytes(8640) + second

    full = run(9600)        # 10 帧 = 0.20 秒：算停顿
    assert len(full) == 3, f"0.2 秒该算停顿：{len(full)} 块"
    assert b"".join(full) == voice + bytes(9600) + second


def test_the_stream_tail_is_not_dropped_after_a_short_quiet() -> None:
    """流末尾：短安静之后还有不足一帧的有声残帧，不能吞掉（独立审查 2026-12-22）。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    voice = np.full(2400, 10000, dtype=np.int16).tobytes()      # 5 帧
    quiet = bytes(960)                                           # 1 帧（<0.2 秒）
    tail = np.full(240, 10000, dtype=np.int16).tobytes()         # 半帧有声 = 480 字节
    events: list[dict] = []
    speaking = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]
    speaking.head = False
    speaking._feed(voice)
    speaking._feed(quiet)
    speaking._feed(tail)
    speaking._end_stream()
    speaking._flush_pause(final=True)

    audio = b"".join(event["pcm"] for event in events if event.get("type") == "audio")
    assert audio == voice + quiet + tail


def test_leading_silence_is_still_capped_to_120ms() -> None:
    """开口前不到 0.2 秒的空白，也得按开头气口规则剪到 0.12 秒，不能原样播。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    lead = bytes(8640)                                           # 0.18 秒 = 9 帧
    voice = np.full(2400, 10000, dtype=np.int16).tobytes()
    events: list[dict] = []
    speaking = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]
    speaking._feed(lead)
    speaking._feed(voice)

    audio = b"".join(event["pcm"] for event in events if event.get("type") == "audio")
    assert audio == bytes(5760) + voice                           # 5760 字节 = 0.12 秒


def test_pause_tier_compression_runs_through_the_frame_feed() -> None:
    """停顿压缩档位要走分帧这条路实测：1 秒空白经 _feed 后按档位压到 0.24 秒上下。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    sr = 24000
    voice = np.full(2400, 10000, dtype=np.int16).tobytes()
    hole = bytes(48000)                                          # 1 秒
    events: list[dict] = []
    speaking = _AnswerVoice(object(), sr, events.append, turn_id=1)  # type: ignore[arg-type]
    speaking.head = False
    speaking.pause_keep_s = 0.24
    for chunk in (voice, hole, voice):
        speaking._feed(chunk)
    speaking._end_stream()
    speaking._flush_pause(final=True)

    audio = b"".join(event["pcm"] for event in events if event.get("type") == "audio")
    kept = len(audio) - 2 * len(voice)
    assert 0.19 <= kept / (sr * 2) <= 0.29


# ---------- 出帧必须落在采样边界上（2026-12-21 审核 P1-2） ----------


def test_pause_frames_never_cut_a_sample_in_half() -> None:
    """气口档位带抖动，秒数乘出来约一半是奇数字节：出帧必须压成偶数。

    奇数字节到了播放器按 int16 解析会抛 ValueError，`_drain` 记成错误、
    整轮后面的声音全丢——老师听到的就是「念一句就没声」。
    """
    import random

    from digital_human.orchestrator import _AnswerVoice, _pause_keep

    voice = _AnswerVoice(object(), 24000, lambda _event: None, turn_id=1)
    random.seed(0)
    for _ in range(2000):
        for rate in (16000, 22050, 24000, 44100, 48000):
            voice.bytes_per_s = rate * 2
            assert voice._frames(_pause_keep("。")) % 2 == 0
            assert voice._frames(_pause_keep("\n")) % 2 == 0
            assert voice._frames(_pause_keep("，")) % 2 == 0


async def test_a_long_pause_is_compressed_to_whole_samples() -> None:
    """两句之间 1 秒空白压短后，吐出来的每一块都必须是偶数字节。"""
    import random

    import numpy as np

    from digital_human.orchestrator import _AnswerVoice, _pause_keep

    loud = (np.ones(7200, dtype=np.int16) * 3000).tobytes()
    silence = np.zeros(24000, dtype=np.int16).tobytes()     # 1 秒空白
    frames = [loud, silence, loud, silence]

    class _Chunk:
        def __init__(self, pcm: bytes) -> None:
            self.pcm, self.words = pcm, []

    class _Task:
        async def audio(self):
            for frame in frames:
                yield _Chunk(frame)

        async def push(self, _text: str) -> None:
            pass

        async def finish(self) -> None:
            pass

        async def close(self) -> None:
            pass

    class _Tts:
        def open(self, **_kwargs):
            return _Task()

    for seed in range(60):
        random.seed(seed)
        emitted: list[int] = []

        def emit(event, sink=emitted):
            if event.get("type") == "audio":
                sink.append(len(event["pcm"]))

        voice = _AnswerVoice(_Tts(), 24000, emit, turn_id=1)
        voice.task = _Tts().open()
        voice.pause_keep_s = _pause_keep("。")
        await voice._drain()

        assert voice.error is None, f"第 {seed} 轮整轮断声：{voice.error}"
        assert emitted, "一声都没出"
        assert all(size % 2 == 0 for size in emitted), f"第 {seed} 轮吐出奇数字节 {emitted}"


async def test_an_odd_chunk_from_the_provider_does_not_kill_the_round() -> None:
    """上游给了一块奇数字节：截掉半个采样继续，这一轮不能因此断声。"""
    import numpy as np

    from digital_human.orchestrator import _AnswerVoice

    frames = [b"\x00\x01" * 480 + b"\x02"] * 4      # 每块都多半个采样

    class _Chunk:
        def __init__(self, pcm: bytes) -> None:
            self.pcm, self.words = pcm, []

    class _Task:
        async def audio(self):
            for frame in frames:
                yield _Chunk(frame)

        async def push(self, _text: str) -> None:
            pass

        async def finish(self) -> None:
            pass

        async def close(self) -> None:
            pass

    class _Tts:
        def open(self, **_kwargs):
            return _Task()

    emitted: list[bytes] = []
    voice = _AnswerVoice(
        _Tts(), 24000,
        lambda event: emitted.append(event["pcm"]) if event.get("type") == "audio" else None,
        turn_id=1,
    )
    voice.task = _Tts().open()
    await voice._drain()

    assert voice.error is None
    assert emitted and all(len(item) % 2 == 0 for item in emitted)
    assert np.frombuffer(b"".join(emitted), dtype=np.int16).size == 480 * len(frames)
