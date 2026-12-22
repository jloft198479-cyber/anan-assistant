"""这节课的账：谁在讲、备过没有、换课散不散。

这一组测试锁的是方案第六节的判据——"当前讲哪份"只有一个答案来源。
"""

from __future__ import annotations

from pathlib import Path

from digital_human import intake
from digital_human.session import Session


def _deck(name: str, tmp_path: Path) -> str:
    path = tmp_path / name
    path.write_text("x", encoding="utf-8")
    return str(path)


def _note(main: str | None = None, *, folder: str | None = None, title: str = "甲"):
    """造一份最简备课笔记：这些用例只关心它挂在哪个锚点（主讲件或文件夹）上。"""
    from digital_human.prep import PrepNote

    return PrepNote(
        folder=folder or r"D:\课",
        title=title,
        main_file=main or "",
        page_count=1 if main else 0,
        supplement_count=0,
        pages={1: f"{title}的第一页"},
    )


def test_nothing_open_has_no_deck() -> None:
    session = Session()
    assert session.path is None
    assert session.source == intake.SOURCE_NONE


def test_plain_open_window_is_a_clue_not_a_deck() -> None:
    """编辑窗口里开着的那份只是线索，来源要标清楚，界面靠它区分。"""
    session = Session()
    session.watch(r"D:\课\甲.pptx", showing=False)
    assert session.source == intake.SOURCE_EDIT
    assert session.path == r"D:\课\甲.pptx"


def test_presenting_beats_everything() -> None:
    session = Session()
    session.pin(r"D:\课\甲.pptx")
    session.watch(r"D:\课\乙.pptx", showing=True)
    assert session.path == r"D:\课\乙.pptx"
    assert session.source == intake.SOURCE_SHOW


def test_a_current_file_without_content_blocks_the_mic(tmp_path: Path) -> None:
    """有当前、还没内容：按麦门要明说，不许退回通用问答装读过。"""
    deck = _deck("甲.pptx", tmp_path)
    session = Session()
    session.pin(deck)
    assert session.ask_gate() == "这份还没读上，先打开或拖入文件"
    session.begin_loading(deck)
    assert session.ask_gate() == "这份还在读，等一下再问"
    session.mark_loaded(deck, (1, 2, 3.0), object())
    assert session.status == "ready"
    assert session.ask_gate() is None


def test_closing_keeps_current_and_content_but_clears_page(tmp_path: Path) -> None:
    """关文档不丢当前、不残留页码；下一次问还是这份。"""
    deck = _deck("甲.pptx", tmp_path)
    session = Session()
    session.pin(deck)
    session.begin_loading(deck)
    lesson = object()
    session.mark_loaded(deck, (1, 2, 3.0), lesson)
    session.set_page(7)
    session.watch(None, False)
    session.set_page(None)
    assert session.path == deck
    assert session.loaded_lesson is lesson
    assert session.loaded_version == (1, 2, 3.0)
    assert session.page is None
    assert session.ask_gate() is None


def test_failed_reload_keeps_the_same_path_content(tmp_path: Path) -> None:
    """同一份重读失败：旧内容还能顶，不要退回空。"""
    deck = _deck("甲.md", tmp_path)
    session = Session()
    session.pin(deck)
    session.begin_loading(deck)
    lesson = object()
    session.mark_loaded(deck, (1, 2, 3.0), lesson)
    session.begin_loading(deck)
    session.mark_failed(deck)
    assert session.status == "ready"
    assert session.loaded_lesson is lesson


def test_switching_to_a_broken_file_does_not_keep_the_old_ready_state(
    tmp_path: Path,
) -> None:
    """同池切到坏文件时，旧资料可留在问答层，但当前状态必须是 failed。"""
    old = _deck("甲.md", tmp_path)
    broken = _deck("坏文件.pptx", tmp_path)
    session = Session()
    session.pin(old)
    session.begin_loading(old)
    lesson = object()
    session.mark_loaded(old, (1, 2, 3.0), lesson)

    session.pin(broken)
    session.begin_loading(broken, keep_old=True)
    session.mark_failed(broken)

    assert session.status == "failed"
    assert session.path == broken
    assert session.loaded_path == broken
    assert session.loaded_lesson is None
    assert session.ask_gate() is None
    assert "坏文件.pptx" in session.failed_notice()


def test_failed_new_file_lets_questions_through_with_a_notice(tmp_path: Path) -> None:
    """读不上的文件不再堵住所有提问（审查问题 6）。

    以前 ask_gate 挡住一切，连课外问题都只回「这份还没读上」；关掉 PowerPoint 也不恢复。
    现在放行（语音那头已退回通用问答），但 `failed_notice` 要有一句实话提醒老师。
    """
    deck = _deck("坏.ppt", tmp_path)
    session = Session()
    session.pin(deck)
    session.begin_loading(deck)
    session.mark_failed(deck)
    assert session.status == "failed"
    assert session.loaded_lesson is None
    assert session.ask_gate() is None
    notice = session.failed_notice()
    assert "坏.ppt" in notice and "读不上" in notice

    # 读好了、或者桌上没当前了：这句提醒就该消失
    session.mark_loaded(deck, (1, 1, 1.0), object())
    assert session.failed_notice() == ""


def test_forgetting_the_current_clears_loaded_content(tmp_path: Path) -> None:
    deck = _deck("甲.pptx", tmp_path)
    session = Session()
    session.pin(deck)
    session.begin_loading(deck)
    session.mark_loaded(deck, (1, 2, 3.0), object())
    session.forget_current()
    assert session.path is None
    assert session.loaded_lesson is None
    assert session.status == "empty"


def test_opening_another_file_moves_the_current(tmp_path: Path) -> None:
    """扁平后只看最后一次动作：老师又打开了一份，当前就跟着它走。

    早先是"老师点过的那份压过活跃窗口"，会跟老师眼里"我现在开着哪份"对不上。
    """
    picked = _deck("甲.pptx", tmp_path)
    session = Session()
    session.pin(picked)
    session.watch(str(tmp_path / "乙.pptx"), showing=False)
    assert session.path == str(tmp_path / "乙.pptx")
    assert session.source == intake.SOURCE_EDIT


def test_presenting_locks_any_pin(tmp_path: Path) -> None:
    """放映锁只在一处：`pin` 也不能把屏幕那份换掉。"""
    current = _deck("甲.pptx", tmp_path)
    other = _deck("乙.pptx", tmp_path)
    session = Session()
    session.watch(current, showing=True)

    assert session.pin(other) is False
    assert session.path == current
    assert session.source == intake.SOURCE_SHOW


def test_presenting_locks_drop_and_prepare() -> None:
    """放映中：删当前、备别的文件，都不能抢走当前；但备好的笔记必须存下（B6）。"""
    session = Session()
    session.watch(r"D:\课\甲.pptx", showing=True)

    session.drop_deck(r"D:\课\甲.pptx")
    session.mark_prepared(r"D:\课\乙.pptx", _note(r"D:\课\乙.pptx"))

    assert session.path == r"D:\课\甲.pptx"
    assert session.prepared == r"D:\课\乙.pptx"
    assert session.note_for(r"D:\课\乙.pptx") is not None, "备好的笔记被吞了"


def test_prepared_deck_carries_the_lesson_with_no_window() -> None:
    """备好课、但还没开 PowerPoint：照样能问，靠的是备好的这份。"""
    session = Session()
    session.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    assert session.path == r"D:\课\甲.pptx"
    assert session.note_for(r"D:\课\甲.pptx") is not None


def test_pin_beats_the_prepared_one() -> None:
    session = Session()
    session.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    session.pin(r"D:\课\乙.pptx")
    assert session.path == r"D:\课\乙.pptx"


def test_closing_and_reopening_the_same_deck_is_not_a_new_lesson() -> None:
    """切出去看备注、关掉重开，都还在同一节课上——不许把这一课的锁弄丢。"""
    session = Session()
    session.pin(r"D:\课\甲.pptx")
    session.watch(r"D:\课\甲.pptx", showing=True)
    session.watch(None, showing=False)
    session.watch(r"D:\课\甲.pptx", showing=True)
    assert session.path == r"D:\课\甲.pptx"
    assert session.source == intake.SOURCE_SHOW
    session.watch(None, showing=False)
    assert session.path == r"D:\课\甲.pptx"      # 锁还在，兜底回得来


def test_presenting_another_deck_starts_a_new_lesson() -> None:
    """老师换课件上课：上一位的页码、"备过哪份"跟着散，屏幕那份另起一摊。

    上一位的**笔记留着**（它挂在甲这份文件上，甲还在桌上就是这一摊的资料）：
    切回甲还能用，不必重备一遍。
    """
    session = Session()
    session.pin(r"D:\课\甲.pptx")
    session.watch(r"D:\课\甲.pptx", showing=True)
    session.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    session.set_page(12)

    assert session.watch(r"D:\课\乙.pptx", showing=True) is True
    assert session.path == r"D:\课\乙.pptx"
    assert session.prepared is None
    assert session.page is None
    assert session.note_for(r"D:\课\甲.pptx") is not None


def test_pinning_another_deck_also_starts_a_new_lesson() -> None:
    session = Session()
    session.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    session.set_page(3)
    assert session.pin(r"D:\课\乙.pptx") is True
    assert session.path == r"D:\课\乙.pptx"
    assert session.prepared is None
    assert session.page is None


def test_pinning_the_same_deck_twice_keeps_the_lesson() -> None:
    session = Session()
    session.pin(r"D:\课\甲.pptx")
    session.set_page(5)
    assert session.pin(r"D:\课\甲.pptx") is False
    assert session.page == 5


def test_the_session_is_the_only_material_list(tmp_path: Path) -> None:
    """清单只活一份，就在 Session 里：标签条和备课框都读它，没有第二处。

    以前它存在磁盘 `materials.json`（按课件指纹分账），换份文件就当换了人——
    那把身份钥匙已经整根拆掉（D13 / D20）。
    """
    session = Session()
    first = _deck("甲.pptx", tmp_path)
    second = _deck("乙.pptx", tmp_path)

    assert session.materials == ()
    assert session.add_materials([first, second]) == 2
    assert session.materials == (first, second)       # 按拖入顺序
    assert session.add_materials([first]) == 0        # 不重复收
    assert session.materials == (first, second)

    assert session.remove_material(first) is True
    assert session.has_material(second) is True
    assert session.has_material(first) is False
    assert session.remove_material(r"D:\课\没拖过.md") is False
    assert session.materials == (second,)


def test_switching_the_current_keeps_the_desk(tmp_path: Path) -> None:
    """换"现在看哪份"是整理桌面，不是换一摊：清单一个字都不能散（D20）。"""
    session = Session()
    first = _deck("甲.pptx", tmp_path)
    second = _deck("乙.pptx", tmp_path)
    session.add_materials([first, second])
    session.pin(first)

    session.pin(second)

    assert session.materials == (first, second)


def test_forgetting_the_current_keeps_the_desk(tmp_path: Path) -> None:
    """`/重来` 忘掉当前那份重读一遍：清单留着，别把老师桌上的资料一起收走。"""
    session = Session()
    deck = _deck("甲.pptx", tmp_path)
    book = _deck("教案.md", tmp_path)
    session.add_materials([deck, book])
    session.pin(deck)
    session.set_page(3)

    session.forget_current()

    assert session.materials == (deck, book)
    assert session.path is None
    assert session.page is None


def test_the_last_removal_empties_the_desk() -> None:
    """收桌子只有一条路：一份一份移走，移完判据就是 `materials` 为空。

    再移同一份要报 False——桌宠靠这个返回值决定要不要重备，第二次假删会
    白跑一遍，正是 D35「删光了还拿已删文件答题」那条路的入口。
    """
    session = Session()
    session.add_materials([r"D:\课\甲.pptx"])
    session.pin(r"D:\课\甲.pptx")

    assert session.remove_material(r"D:\课\甲.pptx") is True
    assert session.materials == ()
    assert session.remove_material(r"D:\课\甲.pptx") is False


def test_dropping_the_deck_also_suppresses_the_edit_window(tmp_path: Path) -> None:
    """从这一课移除的那份，编辑窗口还开着也不算课本。

    不然点完×，PowerPoint 还开着它，下一次刷新就又把它认回来——
    老师看到的是“删了又回来”。
    """
    deck = _deck("甲.pptx", tmp_path)
    session = Session()
    session.watch(deck, showing=False)
    assert session.path == deck

    session.drop_deck()

    assert session.path is None
    session.watch(None, showing=False)
    session.watch(deck, showing=False)
    assert session.path is None


def test_pinning_the_dropped_deck_again_lifts_the_suppression(tmp_path: Path) -> None:
    """删了又亲手定回来（拖一次/点标签）：它就是课本，删除的记号作废。"""
    deck = _deck("甲.pptx", tmp_path)
    session = Session()
    session.watch(deck, showing=False)
    session.drop_deck()

    session.pin(deck)

    assert session.path == deck
    assert session.source == intake.SOURCE_PICKED


def test_an_empty_desk_does_not_deny_the_window_fact() -> None:
    """桌上空了但窗口还开着：开着哪份、在不在放映是外部真相，Session 不替老师否认它。

    原来有个 `end()` 把这几样一次抹掉——那是"下课"的语义，而下课这个动作
    已经不存在了（D20/D21）。现在作废课件由桌宠判状态后做（`detach_lesson`），
    下一帧屏幕事实会把它抬回来：自愈，不靠假数据。
    """
    session = Session()
    session.watch(r"D:\课\甲.pptx", showing=True)
    session.add_materials([r"D:\课\教案.md"])

    session.remove_material(r"D:\课\教案.md")

    assert session.materials == ()
    assert session.window_file == r"D:\课\甲.pptx"
    assert session.showing is True
    assert session.path == r"D:\课\甲.pptx"


def test_a_note_stays_with_the_file_it_came_from(tmp_path: Path) -> None:
    """笔记挂在它自己那份文件上：移走甲，只掉甲的笔记，乙照旧能问。

    这是"软件只认现在摊着哪些文件"（D20）落到笔记上的样子——不是"换当前就散"，
    也不是"落到磁盘上等下一次"。
    """
    a = _deck("甲.pptx", tmp_path)
    b = _deck("乙.pptx", tmp_path)
    session = Session()
    session.add_materials([a, b])
    session.mark_prepared(a, _note(a, title="甲"))
    session.mark_prepared(b, _note(b, title="乙"))

    assert session.note_for(a).title == "甲"
    assert session.note_for(b).title == "乙"

    assert session.remove_material(a) is True

    assert session.note_for(a) is None, "移走的那份，笔记还留在摊上"
    assert session.note_for(b).title == "乙"


def test_emptying_the_desk_drops_every_note(tmp_path: Path) -> None:
    """桌子收空：从这批文件学到的东西整摊作废（D21/D32 判状态，不判按了哪个键）。"""
    a = _deck("甲.pptx", tmp_path)
    session = Session()
    session.add_materials([a])
    session.mark_prepared(a, _note(a))
    session.pin(a)

    session.remove_material(a)

    assert session.materials == ()
    assert session.prepared is None
    assert session.note_for(a) is None


def test_forgetting_the_current_drops_its_note_but_keeps_the_desk(
    tmp_path: Path
) -> None:
    """`/重来`：这份重新认识一遍（笔记跟着没），桌上其他份一个字不动。"""
    a = _deck("甲.pptx", tmp_path)
    b = _deck("乙.pptx", tmp_path)
    session = Session()
    session.add_materials([a, b])
    session.mark_prepared(a, _note(a, title="甲"))
    session.mark_prepared(b, _note(b, title="乙"))
    session.pin(a)

    session.forget_current()

    assert session.note_for(a) is None
    assert session.note_for(b).title == "乙"
    assert session.materials == (a, b), "重来不是收桌子"


def test_a_material_only_lesson_is_found_by_any_file_in_it(tmp_path: Path) -> None:
    """没有课本的那一摊按文件夹记账：文件夹里任何一份都问得到同一份笔记。

    老 `prep.find_for` 就是这个口径（书.md 也认得它那个文件夹的课），只是这本
    账从磁盘搬进了内存。
    """
    book = _deck("书.md", tmp_path)
    folder = str(tmp_path)
    session = Session()
    session.add_materials([book])
    session.mark_prepared(None, _note(folder=folder))

    assert session.note_for(book) is not None
    assert session.note_for(folder) is not None
    assert session.note_for(r"D:\别处\不相干.md") is None


def test_any_file_of_the_pool_finds_the_pools_note(tmp_path: Path) -> None:
    """摊里的任一份都认得出这一摊的笔记，不只主讲件那一把钥匙。

    笔记只挂在主讲件名下。可老师上课放的常常是摊里另一份课件（备课时拿教案当的
    主讲件）：它认不出笔记，挂载就退回「只读正在放的这一份」，其余资料整节课都
    不在它手里——标签条上却还显示几份都在。
    """
    plan = _deck("教案.docx", tmp_path)
    deck = _deck("课件.pptx", tmp_path)
    book = _deck("参考书.pdf", tmp_path)
    session = Session()
    session.add_materials([plan, deck, book])
    note = _note(plan, title="这一摊")
    note.sources = [
        {"name": "教案.docx", "path": plan},
        {"name": "课件.pptx", "path": deck},
        {"name": "参考书.pdf", "path": book},
    ]
    session.mark_prepared(plan, note)

    assert session.note_for(plan).title == "这一摊"
    assert session.note_for(deck) is not None, "摊里的另一份课件认不出这一摊的笔记"
    assert session.note_for(book) is not None
    stray = str(tmp_path / "没拖过.pptx")
    assert session.note_for(stray) is None, "没拖过的文件不许蹭别人的笔记"


def test_the_newest_note_wins_when_two_pools_share_a_file(tmp_path: Path) -> None:
    """换了一份当主讲件重备之后：摊里的文件都归最新那份笔记管，别再拿旧清单读。"""
    a = _deck("甲.pptx", tmp_path)
    b = _deck("乙.pptx", tmp_path)
    c = _deck("参考书.md", tmp_path)
    session = Session()
    session.add_materials([a, b, c])
    old = _note(a, title="旧的")
    old.sources = [{"name": "甲.pptx", "path": a}, {"name": "乙.pptx", "path": b}]
    old.created = 1.0
    new = _note(b, title="新的")
    new.sources = [
        {"name": "乙.pptx", "path": b},
        {"name": "甲.pptx", "path": a},
        {"name": "参考书.md", "path": c},
    ]
    new.created = 2.0
    session.mark_prepared(a, old)
    session.mark_prepared(b, new)

    assert session.note_for(a).title == "新的", "甲还挂着旧笔记，后来拖的参考书就读不到"


def test_preparing_another_deck_does_not_steal_the_pinned_one() -> None:
    """备课是后台活，不是老师的手：老师最后点的是甲，备完乙也不许把当前抢走（B5）。"""
    session = Session()
    session.pin(r"D:\课\甲.pptx")
    session.mark_prepared(r"D:\课\乙.pptx", _note(r"D:\课\乙.pptx", title="乙"))
    assert session.path == r"D:\课\甲.pptx"
    assert session.note_for(r"D:\课\乙.pptx").title == "乙"


def test_marking_prepared_takes_current_only_when_it_is_empty() -> None:
    """当前空着时，备好的主讲件才顶上；老师已点过别的就不动当前。"""
    session = Session()
    session.mark_prepared(r"D:\课\乙.pptx", _note(r"D:\课\乙.pptx", title="乙"))
    assert session.path == r"D:\课\乙.pptx"


def test_pin_switches_the_deck_but_prep_completion_does_not_steal_it() -> None:
    """老师亲手点/改用才换当前；后台备完别的文件只记笔记，不抢当前（B5）。"""
    by_pin = Session()
    by_pin.pin(r"D:\课\甲.pptx")
    by_pin.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    by_pin.set_page(4)
    by_pin.pin(r"D:\课\乙.pptx")

    by_prep = Session()
    by_prep.pin(r"D:\课\甲.pptx")
    by_prep.mark_prepared(r"D:\课\甲.pptx", _note(r"D:\课\甲.pptx"))
    by_prep.set_page(4)
    by_prep.mark_prepared(r"D:\课\乙.pptx", _note(r"D:\课\乙.pptx", title="乙"))

    assert by_pin.path == r"D:\课\乙.pptx"
    assert by_pin.page is None
    assert by_prep.path == r"D:\课\甲.pptx", "备完乙把老师最后点的甲抢走了"
    assert by_prep.page == 4
    # 备好的笔记留着：甲、乙都备过，笔记挂在各自文件上
    assert by_pin.note_for(r"D:\课\甲.pptx") is not None
    assert by_prep.note_for(r"D:\课\甲.pptx") is not None
    assert by_prep.note_for(r"D:\课\乙.pptx") is not None
