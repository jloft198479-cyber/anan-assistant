from __future__ import annotations

import pytest

from digital_human.lesson import ChunkRecord
from digital_human.providers import ProviderError
from digital_human.retrieval import Hit, Retriever, bigram_tokens, tokenize


@pytest.fixture(autouse=True)
def _fresh_vectors():
    """坐标缓存是进程级的：每条测试从空开始，不然上一条算过的这批文字会让下一条
    直接命中缓存，"挂载时算了几次"这类断言就白写了。"""
    from digital_human import retrieval

    retrieval._VECTORS.clear()
    yield
    retrieval._VECTORS.clear()


def _chunk(chunk_id: int, page: int, text: str) -> ChunkRecord:
    return ChunkRecord(id=chunk_id, page=page, source=f"第 {page} 张", text=text)


def test_tokenize_keeps_chinese_terms() -> None:
    tokens = tokenize("这页的极限定义是什么？")
    assert "极限" in tokens
    assert "定义" in tokens


def test_current_page_gets_boosted() -> None:
    chunks = [
        _chunk(1, 1, "极限的定义：当自变量趋近某个值时，函数值趋近某个确定的值。"),
        _chunk(2, 2, "导数的定义：函数在某一点的瞬时变化率。"),
        _chunk(3, 3, "极限的计算方法包括代入法和夹逼定理。"),
    ]
    retriever = Retriever(chunks)

    plain = retriever.search("极限")
    boosted = retriever.search("极限", current_page=1)

    assert plain[0].chunk.page in {1, 3}
    assert boosted[0].chunk.page == 1


def test_no_match_returns_empty() -> None:
    retriever = Retriever([_chunk(1, 1, "极限的定义")])
    assert retriever.search("光合作用") == []


def test_bigram_fallback_still_finds_the_terms() -> None:
    """打包时排掉了 30MB 词典，二字切要能顶住基本检索。"""
    assert "极限" in bigram_tokens("这页的极限是什么")
    assert "定义" in bigram_tokens("极限的定义")


def test_bigram_keeps_latin_and_digits_whole() -> None:
    """纯英文、纯数字本来就该是一个词，别切成半个。"""
    tokens = bigram_tokens("看 PPT 2024 的函数 f(x)")
    assert "ppt" in tokens
    assert "2024" in tokens
    assert "f" in tokens and "x" in tokens


# ---------- 按意思找：两路融合、降级、坐标只放内存（G4 / D28/D29） ----------


class _FakeEmbed:
    """假坐标服务：手工语义空间，好让"按意思"和"按字"故意指向不同段落。"""

    def __init__(self, space: dict[str, list[float]], *, fail: bool = False) -> None:
        self.space = space
        self.fail = fail
        self.calls: list[list[str]] = []

    async def embed(self, texts) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise ProviderError("断网了", kind="network")
        return [self.space.get(text, [0.0, 0.0]) for text in texts]


def _two_chapters() -> list[ChunkRecord]:
    return [
        _chunk(1, 1, "极限的定义：当自变量趋近某个值时，函数值趋近某个确定的值。"),
        _chunk(2, 2, "光合作用是绿色植物把光能变成化学能的过程。"),
    ]


def test_a_chunk_with_no_matching_word_is_not_a_hit() -> None:
    """BM25Plus 给"一个查询词都不含"的段落也留底分（实测 4.39）：融合名次前必须筛掉，
    不然毫不相干的段落会被顶进候选。"""
    retriever = Retriever(_two_chapters())
    assert [hit.chunk.id for hit in retriever.search("光合作用")] == [2]


async def test_a_vague_question_still_finds_the_right_chapter() -> None:
    """D25 缺口三：问"这块我没太懂"这种没有实词的话，按字找一条都捞不到，按意思找能。"""
    chunks = _two_chapters()
    embed = _FakeEmbed({
        chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0], "这块我没太懂": [1.0, 0.0],
    })
    retriever = Retriever(chunks, embedder=embed)
    await retriever.prepare()
    assert retriever.search("这块我没太懂") == []
    hits = await retriever.search_hybrid("这块我没太懂")
    assert [hit.chunk.id for hit in hits] == [1]


async def test_a_chunk_both_paths_agree_on_wins() -> None:
    """RRF：两路都投它，就该排在只有一路投它的前面；只有一路投的也不许丢。"""
    chunks = [
        _chunk(1, 1, "极限的定义"),
        _chunk(2, 2, "极限的计算方法"),
        _chunk(3, 3, "光合作用的过程"),
    ]
    # 按字那路：1、2（3 一个词都不含，被筛掉）；按意思那路：2、3（1 方向正交，被筛掉）
    embed = _FakeEmbed({
        chunks[0].text: [0.0, 1.0], chunks[1].text: [1.0, 0.0],
        chunks[2].text: [0.9, 0.1], "极限": [1.0, 0.0],
    })
    retriever = Retriever(chunks, embedder=embed)
    await retriever.prepare()
    hits = await retriever.search_hybrid("极限")
    assert hits[0].chunk.id == 2
    assert {hit.chunk.id for hit in hits} == {1, 2, 3}


async def test_coordinates_are_computed_at_mount_not_per_question() -> None:
    """挂载时算整批，提问时只算问句那一条——所以不会更慢（D29）。"""
    chunks = _two_chapters()
    embed = _FakeEmbed({
        chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0], "极限": [1.0, 0.0],
    })
    retriever = Retriever(chunks, embedder=embed)
    await retriever.prepare()
    assert embed.calls == [[chunks[0].text, chunks[1].text]]
    await retriever.search_hybrid("极限")
    await retriever.search_hybrid("极限")
    assert embed.calls[1:] == [["极限"], ["极限"]]


async def test_no_coordinates_still_answers_by_words_and_says_it_once() -> None:
    """算不成不许抛错、不许接不了话：退回按字找，说一句，而且只说一次（验收第 10 条）。"""
    retriever = Retriever(_two_chapters(), embedder=_FakeEmbed({}, fail=True))
    await retriever.prepare()
    assert retriever.take_notice() == "按意思找没做成，这一课先按字找"
    assert retriever.take_notice() == ""
    assert [hit.chunk.id for hit in await retriever.search_hybrid("极限")] == [1]


async def test_a_break_mid_lesson_does_not_retry_every_turn() -> None:
    """上课上到一半断了：这一课改用按字找，别每轮都再去撞一次超时。"""
    chunks = _two_chapters()
    embed = _FakeEmbed({
        chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0], "极限": [1.0, 0.0],
    })
    retriever = Retriever(chunks, embedder=embed)
    await retriever.prepare()
    embed.fail = True
    assert [hit.chunk.id for hit in await retriever.search_hybrid("极限")] == [1]
    assert retriever.take_notice() == "按意思找断了，这一课改用按字找"
    calls = len(embed.calls)
    await retriever.search_hybrid("极限")
    assert len(embed.calls) == calls
    assert retriever.take_notice() == ""


def test_a_slow_query_vector_falls_back_this_turn_without_disabling_semantic(monkeypatch) -> None:
    """问句坐标超过短预算：这一题先按字找，但不把整课按意思找关掉（复查 P1-1）。"""
    import asyncio

    from digital_human import retrieval

    class _SlowEmbed:
        def __init__(self) -> None:
            self.calls = 0

        async def embed(self, texts):
            self.calls += 1
            await asyncio.sleep(5)
            return [[1.0, 0.0] for _ in texts]

    chunks = _two_chapters()
    embed = _SlowEmbed()
    retriever = Retriever(chunks, embedder=embed)
    retriever._matrix = retrieval._as_matrix([[1.0, 0.0], [0.0, 1.0]])
    monkeypatch.setattr(retrieval, "QUERY_TIMEOUT_S", 0.05)

    hits = asyncio.run(retriever.search_hybrid("极限"))
    assert [hit.chunk.id for hit in hits] == [1]
    assert embed.calls == 1
    assert retriever._semantic_off is False
    assert retriever.take_notice() == ""


async def test_coordinates_never_touch_the_disk(tmp_path, monkeypatch) -> None:
    """D29 的硬约束：落盘就得按文件指纹认"这份算过没有"，等于把身份钥匙装回去。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    try:
        chunks = _two_chapters()
        await Retriever(
            chunks, embedder=_FakeEmbed({chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0]})
        ).prepare()
        # 只许有运行日志（log() 本来就写它）；坐标一个字节都不许落盘
        assert {path.name for path in tmp_path.rglob("*")} <= {"pet.log"}
    finally:
        config.data_dir.cache_clear()


async def test_the_same_text_reuses_the_memory_cache_and_the_cache_stays_bounded() -> None:
    """同一批文字第二次挂载不重算（放映跟页会反复挂载）；缓存有上限，不许无限长。"""
    from digital_human import retrieval

    chunks = _two_chapters()
    space = {chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0]}
    await Retriever(chunks, embedder=_FakeEmbed(space)).prepare()
    again = _FakeEmbed(space)
    retriever = Retriever(chunks, embedder=again)
    await retriever.prepare()
    assert again.calls == []
    assert retriever._matrix.tolist() == [[1.0, 0.0], [0.0, 1.0]]

    for index in range(retrieval.VECTOR_KEEP + 3):
        one = [_chunk(index, 1, f"第{index}份资料的正文")]
        await Retriever(one, embedder=_FakeEmbed({one[0].text: [1.0, 0.0]})).prepare()
    assert len(retrieval._VECTORS) == retrieval.VECTOR_KEEP


async def test_vectors_live_only_as_one_float32_matrix_and_cache_shares_it() -> None:
    """坐标只存一份矩阵：实例不再另存 Python 列表，内存缓存直接存矩阵共享。"""
    import numpy as np

    from digital_human import retrieval

    chunks = _two_chapters()
    space = {chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0]}
    first = Retriever(chunks, embedder=_FakeEmbed(space))
    await first.prepare()
    assert not hasattr(first, "_vectors")
    assert isinstance(first._matrix, np.ndarray) and first._matrix.dtype == np.float32

    second = Retriever(chunks, embedder=_FakeEmbed(space))
    await second.prepare()
    cached = retrieval._VECTORS[retrieval._corpus_key(chunks)]
    assert isinstance(cached, np.ndarray)
    assert second._matrix is cached


# ---------- 扩章：命中段往它所在的章补齐（D25 缺口二） ----------


def _piece(chunk_id: int, file: str, heading: str, text: str, page: int = 1) -> ChunkRecord:
    return ChunkRecord(
        id=chunk_id, page=page, source=file, text=text, heading=heading, file=file
    )


async def test_search_hybrid_returns_the_whole_section_not_just_the_hit() -> None:
    """接线锁：提问走 search_hybrid，命中的段必须带着整章回来——
    只回命中那 700 字就是话说一半（D25）。"""
    chunks = [
        _piece(1, "教材.md", "光合作用", "光合作用的第一步在叶绿体里进行。"),
        _piece(2, "教材.md", "光合作用", "光合作用的第二段：暗反应把二氧化碳固定成糖。"),
    ]
    retriever = Retriever(chunks)
    hits = await retriever.search_hybrid("暗反应")
    assert {hit.chunk.id for hit in hits} == {1, 2}


def test_hitting_one_piece_brings_back_its_whole_section() -> None:
    """扩章的单元行为：命中的是章里哪段，整章都按文档序回来，像原文一样呈现。"""
    chunks = [
        _piece(1, "教材.md", "光合作用", "光合作用的第一步在叶绿体里进行。"),
        _piece(2, "教材.md", "光合作用", "光合作用的第二段：暗反应把二氧化碳固定成糖。"),
        _piece(3, "教材.md", "呼吸作用", "呼吸作用把有机物氧化分解释放能量。"),
    ]
    retriever = Retriever(chunks)
    # top_k=1：命中的只有一段，扩章后整章都在
    hits = retriever.search("暗反应", top_k=1)
    widened = retriever._widen(hits)
    assert [hit.chunk.id for hit in widened] == [1, 2]   # 整章按文档序，像原文一样呈现


def test_a_section_without_a_heading_stays_put() -> None:
    """没有章结构的散段不给它硬造边界：命中哪段回哪段。"""
    chunks = [
        _piece(1, "笔记.md", "", "随手记的一段，没有标题。"),
        _piece(2, "笔记.md", "", "另一段也没有标题。"),
    ]
    retriever = Retriever(chunks)
    widened = retriever._widen(retriever.search("随手记", top_k=6))
    assert [hit.chunk.id for hit in widened] == [1]


def test_the_budget_stops_the_widening_but_never_drops_a_hit() -> None:
    """预算线只管扩进来的段：线外整章让位，但每个命中点自己必须保住。"""
    huge = "字" * 6000
    chunks = [
        _piece(1, "大书.md", "第一章", huge),
        _piece(2, "大书.md", "第一章", huge),
        _piece(3, "大书.md", "第一章", huge),
        _piece(4, "大书.md", "第一章", huge),
        _piece(5, "大书.md", "第二章", huge),
    ]
    retriever = Retriever(chunks)
    widened = retriever._widen([Hit(chunks[3], 1.0), Hit(chunks[4], 0.5)])
    # 第一章按文档序装到线为止：第 1、2 段各 6000 吃满预算（4 段 24000 > 12000），
    # 第 3 段到线让位、第 4 段是命中点豁免照进；第二章只剩命中原段——引用不丢。
    assert [hit.chunk.id for hit in widened] == [1, 2, 4, 5]
    from digital_human.retrieval import SECTION_BUDGET

    # 真正的账：扩章进来的（第 1、2 段；命中原段不算扩）不许超预算线。
    expanded = [hit.chunk.text for hit in widened if hit.chunk.id not in (4, 5)]
    assert sum(len(text) for text in expanded) <= SECTION_BUDGET


def test_the_most_relevant_section_fills_first() -> None:
    """融合名次决定章的先后：最相关的章先整章装满，别的章只保命中原段。"""
    chunks = [
        _piece(1, "大书.md", "第一篇", "甲" * 6000),
        _piece(2, "大书.md", "第一篇", "甲" * 6000),
        _piece(3, "大书.md", "第二篇", "乙" * 6000),
    ]
    retriever = Retriever(chunks)
    widened = retriever._widen([Hit(chunks[0], 1.0), Hit(chunks[2], 0.9)])
    # 第一篇整章进（两段正好 12000），第二篇到线、只剩命中原段
    assert [hit.chunk.id for hit in widened] == [1, 2, 3]


async def test_the_semantic_path_also_brings_back_the_whole_section() -> None:
    """接线锁的另一半：按意思为主那条路（D29）命中章里的段，整章同样要回来。"""
    chunks = [
        _piece(1, "教材.md", "光合作用", "叶绿体是光合作用的场所。"),
        _piece(2, "教材.md", "光合作用", "暗反应把二氧化碳固定成糖。"),
    ]
    embed = _FakeEmbed({
        chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0], "这块我没太懂": [1.0, 0.0],
    })
    retriever = Retriever(chunks, embedder=embed)
    await retriever.prepare()
    # 问句一个实词都对不上：按字那路一条不剩，全靠语义主路
    assert retriever.search("这块我没太懂") == []
    hits = await retriever.search_hybrid("这块我没太懂")
    assert {hit.chunk.id for hit in hits} == {1, 2}


# ---------- 大部头：算距离用矩阵、索引挂载时就建（审查问题 16） ----------


def test_the_semantic_path_scores_every_chunk_with_one_matrix_product(monkeypatch) -> None:
    """2000 段逐个算余弦要 1.2 秒，而且每次提问都算：改成矩阵一次乘完。

    锁两件事：① 走了矩阵那路（把矩阵拿掉就退回逐段算，这里要能分辨）；
    ② 结果和逐段算的一致（误差 1e-6 以内）。
    """
    import asyncio

    vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.7, 0.7, 0.0]]
    chunks = [_piece(i + 1, "书.md", "", f"第{i + 1}段", page=None) for i in range(3)]
    space = {chunk.text: vector for chunk, vector in zip(chunks, vectors)}
    space["问"] = [0.9, 0.1, 0.0]
    retriever = Retriever(chunks, embedder=_FakeEmbed(space))
    asyncio.run(retriever.prepare())
    assert retriever._matrix is not None
    assert retriever._matrix.shape == (3, 3)

    class _Counting:
        """替身矩阵：记下有没有被乘。numpy 的 ndarray 不许打补丁，只能换对象。"""

        shape = (3, 3)

        def __init__(self):
            self.times = 0

        def __matmul__(self, other):
            self.times += 1
            return real @ other

    real = retriever._matrix
    counting = _Counting()
    retriever._matrix = counting
    hits = asyncio.run(retriever._semantic("问", None))
    assert counting.times == 1, "没走矩阵那路，还是逐段算的"
    assert [hit.chunk.id for hit in hits] == [1, 3, 2]
    from digital_human import retrieval

    expected = {i + 1: retrieval._cosine([0.9, 0.1, 0.0], v) for i, v in enumerate(vectors)}
    for hit in hits:
        assert abs(hit.score - expected[hit.chunk.id]) < 1e-6


def test_warm_builds_the_index_before_the_first_question() -> None:
    """索引在挂载后就建好：第一次提问不用现分词、卡住念字那条线程。"""
    chunks = [_piece(i + 1, "书.md", "", f"第{i + 1}段讲极限", page=None) for i in range(5)]
    retriever = Retriever(chunks)
    assert retriever._built is False
    retriever.warm()
    assert retriever._built is True and retriever._bm25 is not None
    retriever.warm()                                   # 再叫一次不重建、不报错
    assert [hit.chunk.id for hit in retriever.search("极限", top_k=2)] == [1, 2]


def test_a_deck_without_an_embedder_still_gets_its_index_warmed() -> None:
    """没配坐标服务时更靠按字找：索引照样要在挂载时建好（voice 那头接线）。"""
    import inspect

    from digital_human.voice import PetVoice

    source = inspect.getsource(PetVoice._prepare_vectors)
    assert "retriever.warm" in source
    assert "if orch is None or self._embed.embedder is None" not in source, (
        "embedder 为空就提前 return，索引永远等第一次提问才建"
    )


# ---------- 问句坐标维度对不上时退回逐段算（2026-12-21 审核 P3-2） ----------


async def test_a_query_vector_of_another_width_falls_back_instead_of_raising() -> None:
    """语料 2 维、问句 3 维：矩阵乘法会抛 ValueError，而这一路只捕 ProviderError。

    一抛就是整轮问不了。退回逐段算（`zip` 截断，照旧行为），课照上。
    """
    chunks = [
        _piece(1, "书.md", "", "第一段讲极限。", page=None),
        _piece(2, "书.md", "", "第二段讲导数。", page=None),
    ]
    space = {chunks[0].text: [1.0, 0.0], chunks[1].text: [0.0, 1.0], "问": [0.9, 0.1, 0.0]}
    retriever = Retriever(chunks, embedder=_FakeEmbed(space))
    await retriever.prepare()
    assert retriever._matrix is not None and retriever._matrix.shape == (2, 2)

    hits = await retriever._semantic("问", None)

    assert hits, "维度对不上就一条都不给，这轮白问"
