"""2026-12-22 上线前行为漫游 13 条问题的关键回归（Session / 备课框）。

对应问题编号见 docs/排查报告-上线前漫游-2026-12-22.md：
B1/B4（删资料后旧笔记/旧内容立即失效）、B5/B6（备课完成不抢当前、放映中笔记不吞）、
B9（/重来 保留窗口文件的当前）、B10（排队备课不被点击顶掉）。
"""
from __future__ import annotations

import time
from pathlib import Path

from digital_human.prep import PrepNote
from digital_human.prep_ui import Job, PrepPanel
from digital_human.session import Session


def _note(main: str, sources: list[str], *, created: float = 10.0) -> PrepNote:
    return PrepNote(
        folder=str(Path(main).parent),
        title=Path(main).stem,
        main_file=main,
        page_count=1,
        supplement_count=max(0, len(sources) - 1),
        pages={},
        sources=[
            {"name": Path(item).name, "type": "md", "path": item} for item in sources
        ],
        created=created,
    )


def test_removing_a_source_invalidates_other_anchors_and_blocks_until_reprepared() -> None:
    """删掉补充资料 B：挂在主讲件 A 名下的旧笔记也立即失效，重备前不许拿旧内容答（B1/B4）。"""
    a, b = r"D:\课\A.md", r"D:\课\B.md"
    session = Session()
    session.add_materials([a, b])
    old = _note(a, [a, b], created=10.0)
    session.mark_prepared(a, old)
    assert session.note_for(b) is old

    assert session.remove_material(b) is True
    assert session.note_for(a) is None, "旧笔记还把删掉的 B 算在来源里"
    assert session.note_for(b) is None
    assert session.materials_dirty is True
    assert "刚变" in (session.ask_gate() or ""), "重备完成前提问门必须关着"

    fresh = _note(a, [a], created=20.0)
    session.begin_loading(a)
    session.mark_prepared(a, fresh)
    assert session.materials_dirty is True, "备课完成但新内容还没挂好，门必须继续关着"
    assert "刚变" in (session.ask_gate() or ""), "备课刚完成也不许提前放行"
    assert session.note_for(a) is fresh

    session.mark_loaded(a, (1, 1, 20.0), object())
    assert session.materials_dirty is False
    assert session.ask_gate() is None, "新内容挂好后才能放行"


def test_forget_current_keeps_the_open_window_file_as_current() -> None:
    """/重来 忘掉笔记，但不否认窗口里开着的那份：它仍然是当前（B9）。"""
    a = r"D:\课\A.md"
    session = Session()
    session.add_materials([a])
    session.watch(a, showing=True)
    session.set_page(3)
    session.mark_prepared(a, _note(a, [a]))

    session.forget_current()

    assert session.path == a
    assert session.source == "show"
    assert session.window_file == a
    assert session.note_for(a) is None
    assert list(session.materials) == [a], "清单不许被 /重来 动"


def test_external_deck_note_is_pruned_when_teacher_switches_away() -> None:
    """放映/打开的外部课件备出的笔记，老师改点桌上别的之后必须清掉（B6 收口）。"""
    a = r"D:\课\A.md"
    deck = r"D:\别处\函数的极限.pptx"
    session = Session()
    session.add_materials([a])
    session.watch(deck, showing=True)
    note = _note(deck, [deck, a])
    session.mark_prepared(deck, note)
    assert session.note_for(deck) is note

    session.watch(deck, showing=False)   # 退出放映，当前仍是这份外部课件
    session.pin(a)                       # 老师最后一次动作：点桌上 A

    assert session.path == a
    assert session.note_for(deck) is None, "外部课件的笔记还挂在一个既不在桌上也不是当前的路径上"


def test_switching_to_desk_file_drops_stale_external_context_from_voice() -> None:
    """外部课件关上后点回桌上 A：语音手里还带着外部课件时必须卸掉重挂，不能答错上下文。"""
    from types import SimpleNamespace

    from digital_human.pet import PetWindow

    a, b = r"D:\课\A.md", r"D:\课\B.md"
    deck = r"D:\别处\函数的极限.pptx"
    session = Session()
    session.add_materials([a, b])
    session.watch(deck, showing=True)
    old_lesson = SimpleNamespace(
        sources=[{"path": deck}, {"path": a}, {"path": b}],
    )
    session.mark_loaded(deck, (1, 1, 1.0), old_lesson)

    calls: list[str] = []

    class _Voice:
        lesson = old_lesson

        def detach_lesson(self) -> None:
            calls.append("detach")
            self.lesson = None

        def reuses(self, path: str) -> bool:
            return False

        def attach_lesson_file(self, path: str) -> None:
            calls.append(f"attach:{Path(path).name}")

    pet = object.__new__(PetWindow)
    pet._session = session
    pet._voice = _Voice()
    pet._pending_file = None

    session.watch(None, showing=False)   # 关掉外部课件；当前仍停在它上面
    session.pin(a)                       # 老师改点桌面上 A
    pet._load_current(a)

    assert calls == ["detach", "attach:A.md"], "旧外部课件上下文没先卸掉，或没重新挂载 A"
    assert session.status == "loading", "旧内容带外部课件时不能保持 ready 放行提问（会答错上下文）"


def test_removing_a_material_clears_ready_and_blocks_until_new_lesson_mounts() -> None:
    """删补充资料后到新内容挂好前，旧内容必须立刻作废、提问门全程关着（复审 P1）。"""
    from types import SimpleNamespace

    from digital_human.pet import PetWindow

    a, b = r"D:\课\A.md", r"D:\课\B.md"
    session = Session()
    session.add_materials([a, b])
    session.pin(a)
    old_lesson = SimpleNamespace(sources=[{"path": a}, {"path": b}])
    session.mark_prepared(a, _note(a, [a, b], created=10.0))
    session.mark_loaded(a, (1, 1, 10.0), old_lesson)
    assert session.ask_gate() is None

    calls: list[str] = []

    class _Voice:
        preparing = False

        def detach_lesson(self) -> None:
            calls.append("detach")

        def prepare(self, *args, **kwargs) -> None:
            calls.append("prepare")

    pet = object.__new__(PetWindow)
    pet._session = session
    pet._voice = _Voice()
    pet._prep_panel = None
    pet._prep_stale = False
    pet._reprep_wait = None
    pet._prep_waiting = None
    pet._state = "idle"
    pet._show_notice = lambda *args, **kwargs: None
    pet._refresh_tags = lambda: None  # type: ignore[method-assign]

    pet._tag_removed(b)

    assert calls == ["detach", "prepare"]
    assert session.status == "loading", "删完补充资料后不能还保持 ready 放行提问"
    assert session.loaded_lesson is None, "旧挂载还留在会话里"
    assert "刚变" in (session.ask_gate() or "")

    fresh = _note(a, [a], created=20.0)
    session.mark_prepared(a, fresh)
    assert session.materials_dirty is True, "备课完成不等于新内容已挂好"
    assert "刚变" in (session.ask_gate() or ""), "新挂载还没完成就提前放行了"

    session.mark_loaded(a, (1, 1, 20.0), SimpleNamespace(sources=[{"path": a}]))
    assert session.materials_dirty is False
    assert session.ask_gate() is None


def test_same_pool_switch_does_not_detach_a_valid_lesson() -> None:
    """同池正常切换当前文件：旧挂载来源都在桌上，不能误判越界去 detach（反向用例）。"""
    from types import SimpleNamespace

    from digital_human.pet import PetWindow

    a, b = r"D:\课\A.md", r"D:\课\B.md"
    session = Session()
    session.add_materials([a, b])
    session.mark_prepared(a, _note(a, [a, b], created=10.0))
    old_lesson = SimpleNamespace(sources=[{"path": a}, {"path": b}])
    session.mark_loaded(a, (1, 1, 10.0), old_lesson)
    session.pin(b)
    calls: list[str] = []

    class _Voice:
        lesson = old_lesson

        def detach_lesson(self) -> None:
            calls.append("detach")

        def reuses(self, path: str) -> bool:
            return False

        def attach_lesson_file(self, path: str) -> None:
            calls.append(f"attach:{Path(path).name}")

    pet = object.__new__(PetWindow)
    pet._session = session
    pet._voice = _Voice()

    pet._load_current(b)

    assert calls == [], "同池切换不该卸掉合法旧挂载，也不该无谓重挂"
    assert session.status == "ready"


def test_stale_lesson_event_from_old_epoch_is_discarded() -> None:
    """detach 后排队里迟到的旧挂载结果不能写回会话（复审 P1 配套时序保护）。"""
    from types import SimpleNamespace

    from digital_human.pet import PetWindow

    a = r"D:\课\A.md"
    session = Session()
    session.add_materials([a])
    session.pin(a)
    pet = object.__new__(PetWindow)
    pet._session = session
    pet._voice = SimpleNamespace(load_epoch=2)

    pet._handle({
        "type": "lesson", "ok": True, "path": a,
        "version": (1, 1, 1.0),
        "lesson": SimpleNamespace(sources=[{"path": a}]),
        "epoch": 1,
    })

    assert session.loaded_lesson is None
    assert session.status == "empty"


def test_choosing_a_row_does_not_overwrite_a_queued_prep(tmp_path: Path) -> None:
    """排着队的备课不能被一次点击顶掉：先换当前，排队的备课仍照跑（B10）。"""
    a = tmp_path / "A.md"
    b = tmp_path / "B.md"
    a.write_text("# A\n", encoding="utf-8")
    b.write_text("# B\n", encoding="utf-8")
    session = Session()
    session.add_materials([str(a), str(b)])
    panel = PrepPanel(1.0, session=session, folder=str(tmp_path))
    panel.add([str(a), str(b)], already_scanned=True)
    panel.begin_again()
    queued = Job("prep", str(tmp_path), (str(a), str(b)), str(a))
    panel._pending = queued

    row = next(r for r in panel._rows if r.path == str(b))
    panel._choose(row)

    _, first = panel.poll(time.monotonic())
    assert first is not None and first.mode == "focus" and first.main == str(b)
    _, second = panel.poll(time.monotonic())
    assert second is queued, "排队等着的备课被点击覆盖/弄丢了"


def test_queued_prep_job_is_trimmed_to_the_current_desk_before_running(tmp_path: Path) -> None:
    """排着队的旧名单里有刚删的文件：开读前按此刻桌面收口，不能带着已删文件去备。"""
    from digital_human.pet import PetWindow

    c = tmp_path / "C.md"
    c.write_text("# C\n", encoding="utf-8")
    bad = tmp_path / "坏文件.pptx"
    bad.write_bytes(b"bad")
    pet = object.__new__(PetWindow)
    session = Session()
    session.add_materials([str(c)])
    session.pin(str(c))
    pet._session = session
    pet._prep_panel = None
    pet._prep_stale = False
    pet._prep_waiting = None
    prepared: list[tuple] = []

    class _Voice:
        preparing = False

        def prepare(self, path, files=None, **kw):
            prepared.append((path, tuple(files or ()), kw))

    pet._voice = _Voice()
    pet._apply_prep(Job("prep", str(tmp_path), (str(c), str(bad)), str(c)))

    assert prepared and prepared[0][1] == (str(c),)
    assert prepared[0][2].get("no_deck") is False


def test_removing_from_panel_goes_through_the_same_removal_path(tmp_path: Path) -> None:
    """框里点 × 必须走桌宠的统一删除路（否则笔记/语音/加载不会一起作废）。"""
    a = tmp_path / "A.md"
    a.write_text("# A\n", encoding="utf-8")
    removed: list[str] = []
    session = Session()
    session.add_materials([str(a)])
    panel = PrepPanel(1.0, session=session, folder=str(tmp_path), on_remove=removed.append)
    panel.add([str(a)], already_scanned=True)
    row = panel._rows[0]

    panel._remove(row)

    assert removed == [str(a)]