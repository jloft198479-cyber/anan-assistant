"""资料漏斗：一份预算、三档命运、一份缓存。

这里不碰网络、不碰模型：解析在本地做，BM25 在 CPU 上跑。
"""

from __future__ import annotations

import pytest

from digital_human import config, funnel
from digital_human.lesson import ChunkRecord, Lesson, SlideRecord, _split_text


def make_lesson(files: dict[str, str], *, slides: list[str] | None = None,
                root: str = ".", paths: dict[str, str] | None = None) -> Lesson:
    """一页课件 + 若干份资料；资料按真实切法（700 字一片、相邻重叠 100）切开。"""
    texts = slides if slides is not None else ["屏幕上的话。"]
    chunks = [
        ChunkRecord(id=index, page=index, source=f"主课件第 {index} 张", text=text,
                    heading=f"第 {index} 页", file="主课件.pptx")
        for index, text in enumerate(texts, start=1)
    ]
    sources: list[dict] = [{"name": "主课件.pptx", "type": "pptx", "role": "main"}]
    for name, body in files.items():
        for piece in _split_text(body):
            chunks.append(
                ChunkRecord(id=len(chunks) + 1, page=None, source=name, text=piece,
                            heading="第一节", kind="supplement")
            )
        item = {"name": name, "type": name.rsplit(".", 1)[-1], "role": "supplement"}
        if paths and name in paths:
            item["path"] = paths[name]
        sources.append(item)
    return Lesson(
        lesson_id="funnel",
        title="一节课",
        root=root,
        pdf_path=None,
        mode="text",
        slides=[SlideRecord(index=i, title="", text=t) for i, t in enumerate(texts, start=1)],
        chunks=chunks,
        sources=sources,
    )


def test_a_small_material_goes_in_full() -> None:
    """老师自己写的备案几千字：整份进，切片的重叠要裁掉，不能念两遍。"""
    body = "".join(f"第{index}条：这一条讲的是德育目标。\n" for index in range(80))
    layout = funnel.build(make_lesson({"教学备案.md": body}))
    assert "【资料：教学备案.md·全文】" in layout.text
    assert layout.text.count("这一条讲的是德育目标。") == 80


def test_a_big_book_is_peeled_instead_of_dumped() -> None:
    """出版社的教材几万字：只给相关段落，不整本塞。"""
    noise = "".join(f"第{index}段讲别的事。" for index in range(6000))
    layout = funnel.build(make_lesson({"教材.md": noise + "屏幕上的话。这里讲了极限的定义。"}))
    assert "【资料：教材.md·相关段落】" in layout.text
    assert "极限的定义" in layout.text
    assert "第5000段讲别的事。" not in layout.text
    assert len(layout.text) <= funnel.SUPPLEMENT_BUDGET


def test_three_books_all_keep_a_floor() -> None:
    """三本都不小、只有一本最相关：最相关的多占，但谁都不许整份消失。"""
    shared = "屏幕上的话。极限的定义是这样的。"
    files = {
        "甲.md": "".join(f"甲第{index}段：屏幕上的话。\n" for index in range(800)) * 6,
        "乙.md": "".join(f"乙第{index}段：极限的定义。\n" for index in range(800)) * 6,
        "丙.md": "".join(f"丙第{index}段：屏幕上的话和极限的定义。\n" for index in range(800)) * 6,
    }
    layout = funnel.build(make_lesson(files, slides=[shared]))
    for name in files:
        assert f"【资料：{name}·相关段落】" in layout.text, name
        block = layout.text.split(f"【资料：{name}·相关段落】\n", 1)[1]
        block = block.split("【资料：", 1)[0]
        assert len(block) >= funnel.FLOOR_CHARS, f"{name} 只拿到 {len(block)} 字"


def test_everything_shares_one_budget() -> None:
    """没有"资料一份额度、书另一份额度"：加起来就是 3 万字。"""
    files = {f"资料{index}.md": "屏幕上的话。" * 7000 for index in range(3)}
    layout = funnel.build(make_lesson(files))
    assert len(layout.text) <= funnel.SUPPLEMENT_BUDGET


def test_a_file_with_no_match_gets_its_toc_instead_of_vanishing() -> None:
    """跟这一课毫不相干：给目录，让模型知道"有这份东西"，而不是整份不见。"""
    files = {"不相干.md": "# 另一门课\n\n完全不同的内容。" * 6000}
    layout = funnel.build(make_lesson(files))
    assert "【资料：不相干.md·目录】" in layout.text
    assert "第一节" in layout.text            # 目录＝这份资料的标题清单


def test_page_note_cutoff_uses_the_page_score_not_the_file_score() -> None:
    """同一页里谁留下，按这一页的得分裁；整份归一化只负责排序。

    构造：A 段对第 1 页 10 分、对第 2 页只有 1 分；B 段对第 2 页 20 分。
    整份归一化会把 A 排到第 2 页头名（它在这份资料里最典型），于是 B 被
    0.4 的截断丢掉——留下的偏偏是对这一页不相干的那段（2026-11-01 审核 P3-1）。
    """
    shared = funnel.Peel(score=100.0, text="共享段", hits=((1, 10.0), (2, 1.0)))
    page_two = funnel.Peel(score=20.0, text="第 2 页专属", hits=((2, 20.0),))
    a = funnel._Share(funnel.Peeling(name="A.md", chars=800, peels=(shared,)))
    b = funnel._Share(funnel.Peeling(name="B.md", chars=400, peels=(page_two,)))
    a.taken = [shared]
    b.taken = [page_two]

    pages = funnel._page_notes([a, b])

    assert [text for _name, text in pages[2]] == ["第 2 页专属"]
    assert [text for _name, text in pages[1]] == ["共享段"]


def test_a_file_without_headings_falls_back_to_its_opening() -> None:
    """没有标题可列时给开头：两种兜底都得有，否则"目录"就是个空块。"""
    lesson = make_lesson({"书.md": "# 第一章\n\n" + "正文。" * 15000})
    for chunk in lesson.chunks:
        chunk.heading = ""
    layout = funnel.build(lesson)
    assert "【资料：书.md·目录】" in layout.text
    assert "第一章" in layout.text


# ---------- 缓存：同一节课第二次只重算变了的那份 ----------


def _deck_dir(tmp_path):
    """课件夹：捞好的料只记在进程内存里（`funnel._PEELS`），不落盘。"""
    folder = tmp_path / "6.3 分数"
    folder.mkdir()
    return folder


def _clear_peels() -> None:
    """内存缓存是全局的（文件层 + 查询层）：断言命中次数之前先把它倒空。"""
    funnel._FILES.clear()
    funnel._PEELS.clear()


def _lesson_with_file(folder, name: str, body: str, tmp_path):
    """一份真文件 + 指向它的资料清单（指纹靠文件走，不靠内容）。"""
    book = tmp_path / name
    book.write_text(body, encoding="utf-8")
    return make_lesson({name: body}, root=str(folder), paths={name: str(book)})


def test_second_build_reads_the_digest_without_touching_the_file(tmp_path) -> None:
    folder = _deck_dir(tmp_path)
    body = "屏幕上的话。愿景是精神动力之源。" * 40
    lesson = _lesson_with_file(folder, "教参.md", body, tmp_path)
    _clear_peels()

    first = funnel.build(lesson)
    assert first.cached == 0
    assert not list(config.data_dir().rglob("digest.json")), "捞好的料不该落盘（D13）"

    again = funnel.build(lesson)
    assert again.cached == 2      # 课件 + 教参，两份都命中缓存
    assert again.text == first.text


def test_a_changed_file_is_read_again(tmp_path) -> None:
    """文件换了（大小/时间变了）：指纹对不上，这条缓存作废。"""
    folder = _deck_dir(tmp_path)
    _clear_peels()
    lesson = _lesson_with_file(folder, "教参.md", "屏幕上的话。愿景是精神动力之源。", tmp_path)
    funnel.build(lesson)

    changed = _lesson_with_file(
        folder, "教参.md", "屏幕上的话。换成了完全不同的说法。", tmp_path
    )
    again = funnel.build(changed)
    assert again.cached == 1      # 课件没变仍命中；教参变了要重算
    assert "完全不同的说法" in again.text
    assert "精神动力之源" not in again.text


def test_changing_the_deck_repeels_but_full_text_stays(tmp_path) -> None:
    """课件页文字变了：捞段落要重算（它本来就取决于这一课上什么）。"""
    folder = _deck_dir(tmp_path)
    files = {"备案.md": "德育目标。" * 100}
    _clear_peels()
    first = funnel.build(make_lesson(files, root=str(folder)))
    again = funnel.build(
        make_lesson(files, root=str(folder), slides=["换了一页完全不同的内容"])
    )
    assert first.cached == 0
    assert again.cached == 0
    assert "【资料：备案.md·全文】" in again.text


def test_the_peel_cache_stays_bounded(tmp_path) -> None:
    """缓存只记最近备好的那几十份：老师一学期拖过的文件全留着，内存扛不住。"""
    folder = _deck_dir(tmp_path)
    _clear_peels()
    names = [f"资料{index}.md" for index in range(funnel.DIGEST_KEEP + 5)]
    files, paths = {}, {}
    for name in names:
        body = f"屏幕上的话。{name}的内容。" * 30
        book = tmp_path / name
        book.write_text(body, encoding="utf-8")
        files[name], paths[name] = body, str(book)

    funnel.build(make_lesson(files, root=str(folder), paths=paths))

    assert len(funnel._FILES) <= funnel.DIGEST_KEEP
    assert len(funnel._PEELS) <= funnel.DIGEST_KEEP


def test_changing_page_queries_reuses_the_file_digest_and_chapter_notes(tmp_path) -> None:
    """换了一页课件（查询变了）只重捞段，不重新花模型摘章摘要（复查 P2-6）。"""
    _clear_peels()
    calls = []

    def hook(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    folder = _deck_dir(tmp_path)
    half = funnel.SUPPLEMENT_FULL_LIMIT // 2
    files = {"物理.md": {"第一章": "力" * half, "第二章": "热" * half, "第三章": "光" * half}}
    folder_lesson = _chaptered_lesson(files, root=str(folder))
    first = funnel.build(folder_lesson, summarize=hook)
    assert calls == ["物理.md"]
    assert "第一章的一句话" in first.text

    changed = _chaptered_lesson(
        {"物理.md": files["物理.md"]}, root=str(folder)
    )
    changed.slides[0].text = "完全不同的另一页文字"
    changed.chunks[0] = ChunkRecord(
        id=changed.chunks[0].id, page=1, source=changed.chunks[0].source,
        text="完全不同的另一页文字", heading="第 1 页", file="主课件.pptx",
    )
    second = funnel.build(changed, summarize=hook)
    assert calls == ["物理.md"], "换页不该重新花模型摘章摘要"
    assert "第一章的一句话" in second.text
    assert second.cached == 0, "查询变了，捞段不能命中旧查询"


def test_a_stale_entry_never_silently_answers(tmp_path) -> None:
    """页文字换了（查询变了）：老那条缓存不许命中，宁可重算一遍。

    缓存只当性能用——它描述的是"这份资料这一批页码捞出来是什么"。
    拿旧页码的捞取结果答新问题，就是拿错过的事答现在。
    """
    folder = _deck_dir(tmp_path)
    files = {"备案.md": "德育目标。" * 100}
    _clear_peels()
    funnel.build(make_lesson(files, root=str(folder)))
    before = dict(funnel._PEELS)

    again = funnel.build(
        make_lesson(files, root=str(folder), slides=["换成另一页的问法"])
    )
    assert again.cached == 0, "查询变了还命中缓存——那是拿旧页码的捞取答新问题"
    assert before != funnel._PEELS


# ---------- 没有课件：资料照样进，靠每轮提问现捞 ----------


def test_without_a_deck_every_file_still_gets_a_foot_in_the_door() -> None:
    """没有课件时没有"这一页的字"可以比对：给开头让模型知道有什么，
    真正的相关性交给每轮提问的检索。"""
    big = {"书.md": "# 第一章\n\n" + "这是一段讲极限的正文。" * 5000}
    layout = funnel.build(make_lesson(big, slides=[]))
    assert "【资料：书.md·目录】" in layout.text
    # 小份资料照样全文进——没有课件不等于一切都只能给开头
    small = {"教案.md": "教学目标：理解极限。" * 50}
    assert "【资料：教案.md·全文】" in funnel.build(make_lesson(small, slides=[])).text


def test_an_empty_lesson_is_not_an_error() -> None:
    layout = funnel.build(make_lesson({}, slides=[]))
    assert layout.text == ""
    assert layout.tiers == []


# ---------- 笔记 = AI 实际拿到的（2026-11-01 统一后的立命之本） ----------


def test_every_note_piece_is_a_substring_of_the_context(tmp_path) -> None:
    """进每页笔记的每个段落，都必须能在上下文里逐字找到。

    两套选段规则一旦又分家（笔记里出现上下文没有的字），这条就红。
    """
    folder = _deck_dir(tmp_path)
    files = {
        "小资料.md": "教学目标：理解极限。",
        "大书.md": "".join(f"第{index}段讲别的事。" for index in range(2500)) + "极限值的错误一。",
    }
    lesson = make_lesson(files, slides=["屏幕第一页。", "屏幕第二页。"], root=str(folder))
    layout = funnel.build(lesson)

    for page, pieces in layout.pages.items():
        for name, text in pieces:
            assert text in layout.text, f"第 {page} 页笔记里 {name} 的段落不在上下文里"
    # L1 小资料整份在上下文、不挂页，但要让老师看得见它被读了
    assert "教学目标" in layout.text
    assert "小资料.md" in layout.full_texts


def test_changing_the_page_order_invalidates_the_cache(tmp_path) -> None:
    """只换页序（文字集合一模一样）：缓存必须失效。

    页归属是缓存里的派生数据：换了页序却命中旧缓存，笔记就张冠李戴，
    页码必须进缓存键。
    """
    folder = _deck_dir(tmp_path)
    _clear_peels()
    book = tmp_path / "书.md"
    body = "甲内容乙内容。" * 2000
    book.write_text(body, encoding="utf-8")
    paths = {"书.md": str(book)}

    first = funnel.build(make_lesson(
        {"书.md": body}, slides=["讲甲的那一页", "讲乙的那一页"],
        root=str(folder), paths=paths,
    ))
    assert first.cached == 0

    again = funnel.build(make_lesson(
        {"书.md": body}, slides=["讲乙的那一页", "讲甲的那一页"],
        root=str(folder), paths=paths,
    ))
    assert again.cached == 0


def test_page_numbers_follow_the_slides_real_index() -> None:
    """第 1 张空白、第 2 张有字：笔记页号是 2（真页码），不是 1（过滤后序号）。

    大书走 L2 捞段落才有页归属（L1 全文不挂页），所以素材超过单份上限；
    用多字词当共同词——单字会被检索分词扔掉，捞不到任何段落。
    """
    lesson = make_lesson(
        {"书.md": "光合作用是植物制造养料的过程。" * 4000},
        slides=["", "关于光合作用的问题"],
    )
    layout = funnel.build(lesson)

    assert 2 in layout.pages
    assert 1 not in layout.pages


# ---------- 大文件「每章一句话」（D23 / G2·G3） ----------


def _chaptered_lesson(chapters: dict[str, dict[str, str]], root: str = ".") -> Lesson:
    """多章的大文件：files[文件名][章标题] = 章正文；章按真实切法再切 700 字一片。"""
    chunks = [
        ChunkRecord(id=1, page=1, source="主课件第 1 张", text="屏幕上的话。",
                    heading="第 1 页", file="主课件.pptx")
    ]
    sources: list[dict] = [{"name": "主课件.pptx", "type": "pptx", "role": "main"}]
    for name, book in chapters.items():
        for heading, body in book.items():
            for piece in _split_text(body):
                chunks.append(
                    ChunkRecord(id=len(chunks) + 1, page=None, source=name,
                                text=piece, heading=heading, kind="supplement")
                )
        sources.append({"name": name, "type": name.rsplit(".", 1)[-1], "role": "supplement"})
    return Lesson(
        lesson_id="funnel", title="一节课", root=root, pdf_path=None, mode="text",
        slides=[SlideRecord(index=1, title="", text="屏幕上的话。")],
        chunks=chunks, sources=sources,
    )


def _big_book() -> dict[str, dict[str, str]]:
    """三章，总字数大过单份上限才需要地图（按当前全文线现算）。"""
    filler = "甲" * (funnel.SUPPLEMENT_FULL_LIMIT // 2)
    return {"物理.md": {
        "第一章 力学": "力是物体间的相互作用。" + filler,
        "第二章 热学": "热是分子无规则运动的宏观表现。" + filler,
        "第三章 光学": "光既有波动性也有粒子性。" + filler,
    }}


def test_a_big_book_gets_one_line_per_chapter() -> None:
    """大文件的地图是「目录＋每章一句话」：不看正文也知道哪章讲什么（D23）。"""
    _clear_peels()
    calls = []

    def hook(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    layout = funnel.build(_chaptered_lesson(_big_book()), summarize=hook)
    assert calls == ["物理.md"]                      # 超门槛的文件才花这一次
    assert "第一章 力学：" in layout.text and "力学的一句话" in layout.text
    assert "第三章 光学的一句话" in layout.text
    assert "甲" * (funnel.SUPPLEMENT_FULL_LIMIT // 2) not in layout.text   # 开头被句子替掉了


def test_a_hook_failure_falls_back_to_toc_and_head() -> None:
    """钩子挂了不许连累课：地图退回目录＋开头，一份大文件卡不住整批（D24）。"""
    _clear_peels()

    def boom(name, chapters):
        raise RuntimeError("服务挂了")

    layout = funnel.build(_chaptered_lesson(_big_book()), summarize=boom)
    assert "第一章 力学" in layout.text              # 目录还在
    assert "力是物体间的相互作用" in layout.text      # 开头兜底还在
    assert "的一句话" not in layout.text


def test_a_hook_returning_nothing_falls_back_the_same_way() -> None:
    """钩子说「没做成」（返回 None）跟挂了一样处理，不算成功也不算错误。"""
    _clear_peels()
    layout = funnel.build(_chaptered_lesson(_big_book()), summarize=lambda n, c: None)
    assert "第一章 力学" in layout.text
    assert "的一句话" not in layout.text


def test_cancel_during_a_single_source_leaves_no_half_cache() -> None:
    """单份大资料摘要中途点了取消：立刻抛 Cancelled，也不许把半成品写进缓存（D18）。"""
    _clear_peels()
    flag = {"cancelled": False}

    def hook(name, chapters):
        flag["cancelled"] = True
        return [f"{heading}的一句话" for heading, _ in chapters]

    with pytest.raises(funnel.Cancelled):
        funnel.build(
            _chaptered_lesson(_big_book()), summarize=hook,
            check=lambda: flag["cancelled"],
        )
    assert not any(key.startswith("物理.md|") for key in funnel._PEELS)
    assert not any(key.startswith("物理.md|") for key in funnel._FILES)


def test_concurrent_builds_share_the_cache_safely() -> None:
    """备课/挂载/问答三条线程会同时用到漏斗缓存：并发构建不许崩（N2）。"""
    from concurrent.futures import ThreadPoolExecutor

    _clear_peels()
    lesson = _chaptered_lesson(_big_book())

    def hook(name, chapters):
        return [f"{heading}的一句话" for heading, _ in chapters]

    with ThreadPoolExecutor(max_workers=4) as pool:
        layouts = list(pool.map(lambda _: funnel.build(lesson, summarize=hook), range(8)))
    assert all("第一章 力学" in layout.text for layout in layouts)


def test_a_small_file_never_calls_the_hook() -> None:
    """小文件全文都进上下文了，没有地图可言，一次模型也不该花。"""
    _clear_peels()
    calls = []

    def hook(name, chapters):
        calls.append(name)
        return ["用不上"]

    # 两章、总字数远低于单份上限：体量闸该拦住它，一次模型也不该花
    lesson = _chaptered_lesson({"教案.md": {"第一节": "短教案一。" * 5, "第二节": "短教案二。" * 5}})
    funnel.build(lesson, summarize=hook)
    assert calls == []


def test_chapter_notes_come_from_the_cache_on_second_build() -> None:
    """备课期摘好的句子进缓存；问答层那次 build 不传钩子，地图照样带句子。"""
    _clear_peels()
    calls = []

    def hook(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    lesson = _chaptered_lesson(_big_book())
    funnel.build(lesson, summarize=hook)
    assert len(calls) == 1
    again = funnel.build(lesson, defer_large=True)   # 问答层：不传钩子
    assert len(calls) == 1                           # 没有再花一次模型
    assert "力学的一句话" in again.text              # 缓存把句子带了回来


def test_mount_wrote_the_entry_first_prep_still_backfills_the_map() -> None:
    """挂载先建缓存（没带钩子、章笔记为空），备课带着钩子命中时补摘一次（D2）。

    老师单独拖一本大书当当前：挂载那秒地图还是空的，两秒后的自动备课
    若命中缓存直接返回，「每章一句话」就永远做不出来。
    """
    _clear_peels()
    calls = []

    def hook(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    lesson = _chaptered_lesson(_big_book())
    first = funnel.build(lesson, defer_large=True)          # 挂载：不带钩子
    assert calls == []
    assert "的一句话" not in first.text
    second = funnel.build(lesson, defer_large=True, summarize=hook)  # 自动备课
    assert calls == ["物理.md"]                             # 缓存命中也不能把地图跳过
    assert "第一章 力学：" in second.text and "一句话" in second.text
    third = funnel.build(lesson, defer_large=True)          # 回写之后，问答层白拿
    assert calls == ["物理.md"]
    assert "力学的一句话" in third.text


def test_an_old_cache_entry_without_notes_reads_fine() -> None:
    """旧缓存条目没有章句子：防御解析当空处理，不许 KeyError。"""
    peeling = funnel._from_entry("旧资料", {"chars": 10, "peels": []})
    assert peeling.chapter_notes == ()


def test_a_mismatched_summary_is_discarded_not_misplaced() -> None:
    """模型少回一行：整份退回目录＋开头，绝不把 A 章的话错位挂到 B 章名下。"""
    _clear_peels()
    layout = funnel.build(
        _chaptered_lesson(_big_book()), summarize=lambda n, c: ["力学的一句话"]
    )
    assert "的一句话" not in layout.text
    assert "力是物体间的相互作用" in layout.text


def test_partial_chapter_notes_keep_the_good_ones() -> None:
    """某几章没摘成（位置是 None）：只缺那几章，其余照用（审查问题 7）。"""
    _clear_peels()
    layout = funnel.build(
        _chaptered_lesson(_big_book()),
        summarize=lambda n, c: ["力学讲力", None, "光学讲光"],
    )
    assert "第一章 力学：力学讲力" in layout.text
    assert "第三章 光学：光学讲光" in layout.text
    assert "第二章 热学：" not in layout.text


def test_failed_chapter_summary_is_not_retried_on_the_cached_entry() -> None:
    """一份大书这次运行里摘失败过就记一笔：同一摊再备一次不再重烧模型（审查问题 7）。"""
    _clear_peels()
    calls = []

    def boom(name, chapters):
        calls.append(name)
        raise RuntimeError("服务挂了")

    lesson = _chaptered_lesson(_big_book())
    funnel.build(lesson, summarize=boom)
    assert calls == ["物理.md"]
    again = funnel.build(lesson, summarize=lambda n, c: (calls.append(n), ["已摘成"] * len(c))[1])
    assert calls == ["物理.md"]                       # 失败过，不再调模型
    assert "已摘成" not in again.text


def test_a_failed_chapter_summary_is_retried_after_the_cooldown(monkeypatch) -> None:
    """失败缓存带冷却：过一段时间（网络恢复）同一份可以重新摘一次，不是一票否决。"""
    _clear_peels()
    calls = []

    def boom(name, chapters):
        calls.append(name)
        raise RuntimeError("服务挂了")

    def good(name, chapters):
        calls.append(name)
        return [f"{heading}的一句话" for heading, _ in chapters]

    lesson = _chaptered_lesson(_big_book())
    funnel.build(lesson, summarize=boom)
    assert calls == ["物理.md"]
    monkeypatch.setattr(funnel, "NOTES_RETRY_S", 0.0)
    again = funnel.build(lesson, summarize=good)
    assert calls == ["物理.md", "物理.md"]
    assert "力学的一句话" in again.text


def test_files_shut_out_of_the_context_are_named_in_the_notice() -> None:
    """资料太多、有文件一个字都没进上下文：得在给老师的那句里点名（审查问题 10）。

    以前只有「捞了多少字」那一句；15 份挤掉 10 份时提醒是空字符串，老师零提示。
    """
    files = {f"资料{index:02d}.md": "这一份自己的内容。" * 5000 for index in range(15)}
    layout = funnel.build(make_lesson(files))
    toc_only = [tier for tier in layout.tiers if " 目录(" in tier]
    assert len(toc_only) == 15, "15 份大部头都该只剩目录，不然这条用例测不到东西"
    assert "只看了目录" in layout.notice and "15 份" in layout.notice
    assert "资料00.md" in layout.notice
    assert len(layout.notice) <= 80, "这句要随「已备好」一起上条，超过 80 字会被截"


def test_files_that_got_nothing_at_all_are_named_too() -> None:
    """额度一个字都没分到的那几份（连目录都没进）：点名说「没读进来」。"""
    files = {f"资料{index}.md": "字" * 14000 for index in range(15)}
    layout = funnel.build(make_lesson(files))
    assert "没读进来" in layout.notice
    assert len(layout.notice) <= 80


def test_the_question_layer_does_not_peel_a_big_book_it_will_not_use(monkeypatch) -> None:
    """问答层对大文件只留地图，捞的段根本不用：别白算那 6 秒（审查问题 16）。"""
    _clear_peels()
    calls: list[int] = []
    real = funnel._top_pieces

    def counting(chunks, queries):
        calls.append(sum(len(chunk.text) for chunk in chunks))
        return real(chunks, queries)

    monkeypatch.setattr(funnel, "_top_pieces", counting)
    big = "字" * (funnel.SUPPLEMENT_FULL_LIMIT + 5000)
    funnel.build(make_lesson({"大书.md": big, "小资料.md": "屏幕上的话。" * 50}),
                 defer_large=True)
    assert all(total <= funnel.SUPPLEMENT_FULL_LIMIT for total in calls), (
        "问答层仍对大文件捞了段"
    )
    assert len(calls) == 2, "小文件该捞的没捞"


def test_the_prep_layer_backfills_what_the_question_layer_skipped() -> None:
    """问答层先来过（大文件没捞段）、备课层随后要段：从缓存补算，不让备课层少段。"""
    _clear_peels()
    big = ("屏幕上的话。极限的定义。" * 100) + "字" * funnel.SUPPLEMENT_FULL_LIMIT
    lesson = make_lesson({"大书.md": big})
    funnel.build(lesson, defer_large=True)             # 问答层：跳过
    def _big_query():
        fp = next(key for key, item in funnel._FILES.items()
                  if item["chars"] > funnel.SUPPLEMENT_FULL_LIMIT)
        return next(item for key, item in funnel._PEELS.items() if key.startswith(fp + "|"))
    assert _big_query()["peels"] == [] and _big_query()["peels_deferred"] is True

    layout = funnel.build(lesson)                     # 备课层：补算
    assert _big_query()["peels_deferred"] is False
    assert _big_query()["peels"], "备课层来了也没补算"
    assert "相关段落" in " ".join(layout.tiers) or "目录" in " ".join(layout.tiers)


# ---------- 档位名字不从字符串里切（2026-12-21 审核 P3-1） ----------


def test_a_file_name_that_looks_like_a_tier_is_named_whole() -> None:
    """文件名里带「 目录(」：提醒里必须报整份名字，不能被当成档位标记切掉半个。

    早先是 `tier.split(" 目录(")[0]` 从档位文字里倒推文件名——`第3章 目录(1).md`
    会被切成「第3章」，老师看到的提醒张冠李戴。
    """
    noise = "".join(f"第{index}段讲别的事。" for index in range(6000))
    lesson = make_lesson({"第3章 目录(1).md": noise})

    layout = funnel.build(lesson)

    assert "第3章 目录(1).md 只看了目录" in layout.notice
    assert "；第3章 只看了目录" not in layout.notice


def test_a_file_name_that_looks_like_shut_out_is_named_whole() -> None:
    """同理：文件名里带「 没进上下文」也不能被切。"""
    noise = "".join(f"第{index}段讲别的事。" for index in range(3000))
    lesson = make_lesson({"甲 没进上下文.md": noise})

    layout = funnel.build(lesson, budget=1)

    assert "甲 没进上下文.md" in layout.notice
