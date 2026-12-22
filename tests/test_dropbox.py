from __future__ import annotations

import struct
import time
from pathlib import Path
from typing import Any

import pytest

from digital_human import dropbox
from digital_human.prep_ui import PrepPanel
from digital_human.session import Session


def _session(deck: str | Path | None = None, *, showing: bool = False) -> Session:
    """造一节课的账：当前是谁、在不在放映，都由 Session 一处说了算。"""
    session = Session()
    if deck:
        session.watch(str(deck), showing=showing)
    return session


def _hdrop(paths: list[str]) -> bytes:
    """按 Windows 的 CF_HDROP 内存布局造一段数据：20 字节头 + 宽字符路径串。"""
    body = "\x00".join(paths) + "\x00\x00"
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    return header + body.encode("utf-16-le")


def _make_deck(path: Path, text: str = "第 1 页") -> Path:
    """点一行换课本现在要真探一次文件：假的空 pptx 会被当成打不开拒掉。"""
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(0, 0, 300, 120).text_frame.text = text
    prs.save(path)
    return path


def test_parse_dropfiles_reads_wide_paths() -> None:
    paths = [r"C:\桌面\7.2.pptx", r"C:\桌面\7.2 教案.md"]
    assert dropbox.parse_dropfiles(_hdrop(paths)) == paths


def test_parse_dropfiles_ignores_garbage() -> None:
    assert dropbox.parse_dropfiles(b"") == []
    assert dropbox.parse_dropfiles(b"\x00" * 4) == []


class _FakeData:
    """假 IDataObject：只认 CF_HDROP 那一份内存，够测 `_paths_of` 就行。"""

    def __init__(self, blob: bytes) -> None:
        self._blob = blob

    def GetData(self, fmt):
        assert fmt[0] == 15, "CF_HDROP 是 15；pythoncom 没有 CF_HDROP 这个名字"
        return self._blob, fmt[4]


def test_paths_of_reads_hdrop_from_data_object() -> None:
    paths = [r"C:\桌面\7.2.pptx"]
    assert dropbox._paths_of(_FakeData(_hdrop(paths))) == paths


class _FakeStgMedium:
    """pywin32 新形状：`GetData` 直接给 PySTGMEDIUM 对象，内存挂在 `.data` 上。

    真机 2026-10-27 07:07 从资源管理器拖多份时就是这种：只认元组的老代码
    两份分支都落空，悬停亮着、松手一份也进不来。
    """

    def __init__(self, blob: bytes) -> None:
        self.data = blob
        self.tymed = 1


def test_paths_of_reads_pystgmedium_shape() -> None:
    paths = [r"C:\桌面\7.2.pptx", r"C:\桌面\教案.md"]
    data = _FakeData(b"")
    data.GetData = lambda _fmt: _FakeStgMedium(_hdrop(paths))
    assert dropbox._paths_of(data) == paths


def test_drop_hands_files_over_and_returns_effect() -> None:
    """松手必须真的把路径交出去：早先 Drop 里的异常会让 OLE 只当这次拖放失败。"""
    got: list[str] = []
    target = dropbox.DropTarget(lambda hot: None, got.extend)
    paths = [r"C:\桌面\7.2.pptx", r"C:\桌面\教案.md"]
    effect = target.Drop(_FakeData(_hdrop(paths)), 0, (0, 0), dropbox.DROPEFFECT_COPY)
    assert effect == dropbox.DROPEFFECT_COPY
    assert got == paths


def test_panel_measures_and_renders_without_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不开窗口也要能量尺寸、能画出图：布局错了会当场炸，不用等真机。"""
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    panel = PrepPanel(1.0, session=_session(deck))
    panel._measure()
    assert panel._w > 0 and panel._h > panel._box[3]
    image = panel._render()
    assert image.size == (panel._w, panel._h)


def test_panel_payload_picks_current_deck(tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """方案 A：正在放映的那份是主讲件，哪怕清单里另有大得多的 pptx。"""
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x" * 10)
    other = tmp_path / "旧版.pptx"
    other.write_bytes(b"x" * 9999)
    note = tmp_path / "教案.md"
    note.write_text("# 教案\n", encoding="utf-8")

    panel = PrepPanel(1.0, session=_session(deck))
    panel.add([str(other), str(note), str(deck)])
    job = panel._payload()

    assert job.folder == str(tmp_path.resolve())
    assert job.main == str(deck.resolve())
    assert job.mode == "prep"
    # 清单按拖入顺序，正在放映那份是主讲件——不是"最大的那份"
    assert [Path(item).name for item in job.files] == ["旧版.pptx", "教案.md", "7.2.pptx"]


def test_panel_height_stays_put_when_rows_arrive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗口尺寸一变，`UpdateLayeredWindow` 就会拒收那一帧——表现是松手文件不进来。"""
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    panel = PrepPanel(1.0, session=_session(deck))
    panel._measure()
    before = (panel._w, panel._h)
    for index in range(9):
        note = tmp_path / f"资料{index}.md"
        note.write_text("# x\n", encoding="utf-8")
        panel.add([str(note)])
        assert (panel._w, panel._h) == before
    assert panel._overflow == 3


class _FakeWindow:
    """够 PrepPanel 画图用的空壳：真机上这块是 UpdateLayeredWindow。"""

    def __init__(self) -> None:
        self.hwnd = 1
        self.x = self.y = 0
        self.frames = 0

    def set_hit_map(self, alpha) -> None:
        pass

    def push(self, bgra) -> None:
        self.frames += 1

    def move(self, x: int, y: int) -> None:
        self.x, self.y = x, y

    def destroy(self) -> None:
        pass


def _panel_with_fake_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PrepPanel:
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    panel = PrepPanel(1.0, session=_session(deck))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(deck)])
    return panel


def _auto_start(panel: PrepPanel) -> tuple[bool, Any]:
    """把时钟拨到自动备课那一点：清单动过两秒，它自己就该开读。"""
    assert panel._auto_at is not None, "清单变了却没排自动备课"
    return panel.poll(panel._auto_at + 0.01)


def _apply_focus(panel: PrepPanel) -> Any:
    """把点行交出来的 focus 任务按桌宠那条路走一遍：写进 session。"""
    closed, job = panel.poll(10**6)
    assert closed is False and job is not None and job.mode == "focus"
    panel._session.pin(job.main)
    return job


def test_showing_the_panel_does_not_paint_an_empty_frame_first(monkeypatch) -> None:
    """拖入落地时先建窗、马上 add 文件再画：建窗那一下不能先画一张空框（同一帧重绘两次）。"""
    from digital_human import prep_ui as ui
    from digital_human.session import Session

    deck = Path("7.2.pptx").resolve()
    created: list[_FakeWindow] = []

    def make_window(*_a, **_k):
        win = _FakeWindow()
        created.append(win)
        return win

    monkeypatch.setattr(ui, "LayeredWindow", make_window)
    monkeypatch.setattr(ui.dropbox, "attach", lambda *_a, **_k: (object(), False))
    monkeypatch.setattr(ui, "cursor_pos", lambda: (100, 100))
    monkeypatch.setattr(ui, "virtual_screen_rect", lambda: (0, 0, 1920, 1080))

    panel = ui.PrepPanel(1.0, session=Session())
    panel.add([str(deck)])
    assert created == [] or created[0].frames == 0
    panel.show_at()
    win = created[0]
    assert win.frames == 0, "建窗时不该先画空框"
    assert panel._dirty is True

    panel.poll(time.monotonic())  # 下一帧兜底画一次（不等到自动备课的 2 秒）
    assert win.frames == 1
    assert panel._dirty is False


def test_panel_keeps_the_box_open_while_the_reading_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """交完清单不能马上关框：老师看到的是“拖进去的东西闪一下就没了”。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    closed, result = _auto_start(panel)
    assert closed is False
    assert result is not None
    assert panel._phase == "prep"

    assert panel.progress(3, 9) is True
    assert panel._render().size == (panel._w, panel._h)

    assert panel.finish(True, "《7.2》 9 页 · 资料 0 份") is True
    assert panel._phase == "done"
    closed, result = panel.poll(panel._close_at + 0.01)
    assert closed is True
    assert result is None


def test_panel_keeps_the_list_when_prep_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没备成时框和清单都得留着，不能只剩卡片上闪四秒的一行字。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    panel.finish(False, "备课失败：资料里没找到能读的文字")

    assert panel._phase == "fail"
    assert panel._close_at is None
    closed, result = panel.poll(10**6)
    assert closed is False
    assert result is None
    assert [row.name for row in panel._rows] == ["7.2.pptx"]
    assert panel._primary_label() == "再试一次"


def test_finished_result_is_never_offered_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """框里“再试一次”和自动备课走同一条路：清单只能交一次。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _closed, first = _auto_start(panel)
    assert first is not None
    panel.finish(False, "备课失败")
    closed, second = panel.poll(10**6)
    assert second is None
    assert closed is False


def test_failed_panel_accepts_a_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失败界面写着「补一份能读的资料」：那就得收得下，并回到可编辑态。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    panel.finish(False, "备课失败")
    assert panel._phase == "fail"

    note = tmp_path / "教案.md"
    note.write_text("# 教案\n分数这一节。\n", encoding="utf-8")
    panel.add([str(note)])

    assert panel._phase == "edit"                 # 不再停在「× 没备成」
    assert [row.name for row in panel._rows] == ["7.2.pptx", "教案.md"]
    assert panel._note != "这一批正在读，读完再拖新的"
    # 补完资料不用再点：两秒后自己接着读
    closed, job = _auto_start(panel)
    assert closed is False and job is not None
    assert job.mode == "prep"
    assert [Path(item).name for item in job.files] == ["7.2.pptx", "教案.md"]


def test_click_outside_closes_the_panel_but_still_reads_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点窗外＝关掉，但已经收下的文件照样读：拖进来本来就是让它读。

    早先关框等于放弃备课——老师得多点一次按钮，才敢关窗。
    """
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    panel._click(-40, -40)

    assert panel.alive is False                   # 框真的关了
    closed, job = panel.poll(10**6)
    assert closed is False and job is not None    # 这一轮照常交出去
    assert job.mode == "prep"
    assert [Path(item).name for item in job.files] == ["7.2.pptx"]
    closed, _job = panel.poll(10**6)
    assert closed is True                         # 交完自己收尾
    assert [Path(item).name for item in panel._session.materials] == ["7.2.pptx"]


def test_closing_without_touching_the_list_does_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只是打开看一眼清单就关掉：不读。没动过清单，就没排自动备课。"""
    deck = _make_deck(tmp_path / "7.2.pptx", "7.2")
    session = _session(deck)
    session.add_materials([str(deck)])

    panel = PrepPanel(1.0, session=session, folder=str(tmp_path))
    panel._measure()
    panel._window = _FakeWindow()
    panel._click(-40, -40)

    assert panel.alive is False
    closed, job = panel.poll(10**6)
    assert closed is True and job is None


# ---------- 扁平：已有当前时拖入只加资料，不再问"要不要换" ----------


def test_new_files_keep_the_existing_current_and_do_not_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正用着 A（已备过）又拖进 B：B 直接当资料，当前还是 A。

    2026-11-02 扁平化：去掉格式强弱与「要不要换课本」问句；
    要换当前，点 B 那一行或它的标签。
    """
    current = tmp_path / "7.2.pptx"
    current.write_bytes(b"x")
    other = tmp_path / "7.3.pptx"
    other.write_bytes(b"x")

    panel = PrepPanel(1.0, session=_session(current), prepared=str(current))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(other)])

    closed, job = _auto_start(panel)
    assert closed is False and job is not None
    assert job.main == str(current.resolve())
    assert str(other.resolve()) in job.files


def test_adding_materials_to_a_prepared_deck_repreps_automatically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """课本没换也要重读：资料变了，AI 拿到的上下文就得跟着变。"""
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    note = tmp_path / "教案.md"
    note.write_text("# 教案\n", encoding="utf-8")

    panel = PrepPanel(1.0, session=_session(deck), prepared=str(deck))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(note)])

    # 光看清单：课本没换，不必重跑
    assert panel._payload().mode == "docs"
    # 但自动备课走的是「清单变了就重读」，不让新资料停在清单里
    closed, job = _auto_start(panel)
    assert closed is False and job is not None
    assert job.mode == "prep"
    assert job.main == str(deck.resolve())
    assert [Path(item).name for item in job.files] == ["7.2.pptx", "教案.md"]


def test_cancel_returns_the_panel_to_editable_and_is_reported_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点「取消」：叫停后台只报一次，框回到可再备的清单状态。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    assert panel._phase == "prep"

    left, top, width, height = panel._cancel_rect
    panel._click(left + width // 2, top + height // 2)

    assert panel.take_cancel() is True
    assert panel.take_cancel() is False
    assert panel.finish(False, "备课已取消，笔记没写盘", cancelled=True) is True
    assert panel._phase == "edit"
    assert [row.name for row in panel._rows] == ["7.2.pptx"]


# ---------- 备课中/备好了再拖：照样收下，不丢文件（D1） ----------


def test_adding_files_during_prep_queues_the_next_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """备课没读完再拖：照样收下，手头这批读完接着读它们（D1）。

    早先这里拒收：小人气泡说着「✓ 收下了」，框里却把文件扔了。
    """
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    assert panel._phase == "prep"

    note = tmp_path / "参考书.md"
    note.write_text("# 参考书\n", encoding="utf-8")
    panel.add([str(note)])

    # 先收下：清单和框读的是同一份账，一份不少
    assert [Path(item).name for item in panel._session.materials] == ["7.2.pptx", "参考书.md"]
    assert [row.name for row in panel._rows] == ["7.2.pptx", "参考书.md"]
    assert "收下 1 份" in panel._note

    # 手头这批读完：下一轮当场排上，不用老师再点
    assert panel.finish(True, "《7.2》 1 页 · 资料 0 份") is True
    closed, job = panel.poll(10**6)
    assert closed is False and job is not None and job.mode == "prep"
    assert [Path(item).name for item in job.files] == ["7.2.pptx", "参考书.md"]
    assert panel._phase == "prep"


def test_adding_files_in_the_done_linger_starts_another_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """备好了、框还没关的这几秒里再拖：照样收下，马上接着读（D1）。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    panel.finish(True, "《7.2》 1 页 · 资料 0 份")
    assert panel._phase == "done"

    note = tmp_path / "参考书.md"
    note.write_text("# 参考书\n", encoding="utf-8")
    panel.add([str(note)])

    assert [Path(item).name for item in panel._session.materials] == ["7.2.pptx", "参考书.md"]
    closed, job = panel.poll(10**6)
    assert closed is False and job is not None and job.mode == "prep"
    assert [Path(item).name for item in job.files] == ["7.2.pptx", "参考书.md"]
    assert panel._phase == "prep"
    assert panel._close_at is None            # 原来排好的"自己关"让位给新一轮


def test_begin_again_pulls_the_failed_box_back_to_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语音迟到补跑那一轮：框得从「× 没备成」回到「正在备课」，进度才画得出来。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    panel.finish(False, "语音还没起来")
    assert panel._phase == "fail"

    panel.begin_again()
    assert panel._phase == "prep"
    assert panel.progress(1, 5) is True           # 进度条重新认这个框


def test_begin_again_turns_a_fresh_edit_box_into_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上一轮读完了轮到这一批：`begin_again()` 得把还没开读的新框拉进「正在备课」。

    只认失败态的话，被 `hold()` 按住的新框会永远停在编辑态：清单在、
    课本不在，老师问一句就是空着答。
    """
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    note = tmp_path / "参考书.md"
    note.write_text("# 参考书\n", encoding="utf-8")
    panel = PrepPanel(1.0, session=_session(deck))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(note)])
    assert panel._phase == "edit"

    panel.hold("手头这批读完就接着读，不用再动")
    panel.begin_again()

    assert panel._phase == "prep"
    assert panel.progress(1, 5) is True


def test_holding_the_box_stops_it_from_starting_a_second_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上一轮还在读：`hold()` 得把两秒自动开读撤掉，便签还得常驻（D1）。

    撤不干净，两秒后新框自己撞上在跑那轮，voice 只回「正在备课，等它读完」
    就把活扔了——框停在「正在备课」，最后还被上一轮的结果误判成「已备好」。
    """
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    note = tmp_path / "参考书.md"
    note.write_text("# 参考书\n", encoding="utf-8")
    panel = PrepPanel(1.0, session=_session(deck))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(note)])
    assert panel._auto_at is not None
    assert panel.waiting_for_turn is True         # 正等两秒后自己开读

    panel.hold("手头这批读完就接着读，不用再动")

    assert panel._auto_at is None                 # 不再自己抢跑
    assert panel.waiting_for_turn is False
    assert panel._note_until == float("inf")      # 便签常驻，四秒抹不掉
    closed, job = panel.poll(10**6)
    assert closed is False and job is None        # 谁也没把这一批塞进上一轮


def test_cancelling_says_it_is_stopping_then_keeps_the_result_on_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点取消的当刻改口「正在停下」，停下后那句结果一直留着（D1 反馈）。

    用户反馈失败/取消从来没见过提示：一是只闪四秒，二是状态卡还在画
    「正在备课＋进度条」，两处话打架，看着像没点着。
    """
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    _auto_start(panel)
    assert panel._phase == "prep"

    left, top, width, height = panel._cancel_rect
    panel._click(left + width // 2, top + height // 2)

    assert panel._stopping is True
    assert panel._render().size == (panel._w, panel._h)

    assert panel.finish(False, "备课已取消，清单还在", cancelled=True) is True
    assert panel._stopping is False                # 停下了，别一直挂着「正在停下」
    assert panel._phase == "edit"
    assert panel._note_until == float("inf")       # 结果常驻，等下个动作换掉
    assert "取消" in panel._note


# ---------- 自动备课：拖进来松手就排上，不用老师再点 ----------


def test_dropping_files_starts_reading_after_a_short_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拖进来就排上自动备课；那两秒只是给"一次拖几份"留的松手间隔。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)

    assert "这就开始读" in panel._note            # 收下那句话得说清下一步
    assert panel.poll(panel._auto_at - 0.1) == (False, None)   # 还没到点，不抢跑
    closed, job = _auto_start(panel)
    assert closed is False and job is not None
    assert panel._phase == "prep"


def test_teacher_picks_the_deck_by_clicking_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拖进三份 pptx：点哪一行，哪一份才是课本。

    早先只能靠"清单里第一份"猜，老师拖 A、B、C 进去就是 A，没法改。
    """
    decks = []
    for name in ("7.1.pptx", "7.2.pptx", "7.3.pptx"):
        decks.append(_make_deck(tmp_path / name, name))

    panel = PrepPanel(1.0, session=Session())
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(item) for item in decks])

    # 拖入时由接收那一层定当前：清单第一份（和 intake 同一套规则）
    panel._session.pin(str(decks[0]))
    assert Path(panel._current_main() or "").name == "7.1.pptx"

    row = panel._rows[2]
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)   # 点第三行主体
    _apply_focus(panel)

    assert Path(panel._current_main() or "").name == "7.3.pptx"
    assert Path(panel._payload().main).name == "7.3.pptx"     # 交给后台的就是它
    assert "7.3.pptx" in panel._note                          # 点完得说一声
    assert len(panel._rows) == 3                              # 点行不是删除

    # 右边那个 × 才是删除
    cx, cy, cw, ch = row.close
    panel._click(cx + cw // 2, cy + ch // 2)
    assert [item.name for item in panel._rows] == ["7.1.pptx", "7.2.pptx"]


def test_clicking_a_deck_row_survives_being_the_current_deck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在放映的那份本来就是课本：点别的行照样换得动。

    放映锁在 Session 里判；没在放映时老师亲手点的优先——不然"打开着"
    那份会把老师的选择永远压住。
    """
    showing = _make_deck(tmp_path / "7.2.pptx", "7.2")
    other = _make_deck(tmp_path / "7.3.pptx", "7.3")

    panel = PrepPanel(1.0, session=_session(showing))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(other)])

    assert Path(panel._payload().main).name == "7.2.pptx"     # 先认屏幕那份

    row = panel._rows[0]
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)
    _apply_focus(panel)

    assert Path(panel._payload().main).name == "7.3.pptx"


def test_clicking_an_oversized_row_can_make_it_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点一本十几万字的书：扁平后它能当当前；整份读不完交给漏斗摘录。"""
    current = _make_deck(tmp_path / "7.2.pptx", "7.2")
    book = tmp_path / "大书.md"
    book.write_text("# 大书\n\n" + "正文。" * 60000, encoding="utf-8")

    panel = PrepPanel(1.0, session=_session(current))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(book)])

    row = panel._rows[0]
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)
    _apply_focus(panel)

    assert Path(panel._payload().main).name == "大书.md"
    assert "当前" in panel._note
    assert [item.name for item in panel._rows] == ["大书.md"]   # 点行不是删除


def test_clicking_a_row_only_reports_focus_without_reading(
    tmp_path: Path,
) -> None:
    """只换当前：点行立刻交一根指针，不重读整批资料。"""
    deck = _make_deck(tmp_path / "7.2.pptx", "7.2")
    other = _make_deck(tmp_path / "7.3.pptx", "7.3")
    session = _session(deck)
    session.add_materials([str(deck), str(other)])

    panel = PrepPanel(1.0, session=session, folder=str(tmp_path))
    panel._measure()
    panel._window = _FakeWindow()

    row = next(item for item in panel._rows if item.name == "7.3.pptx")
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)

    closed, job = panel.poll(10**6)
    assert closed is False
    assert job.mode == "focus"
    assert Path(job.main).name == "7.3.pptx"
    assert panel._phase == "edit"          # 没有进"正在读"


def test_a_material_only_box_anchors_to_the_file_its_own_folder(
    tmp_path: Path,
) -> None:
    """只拖了 docx：备课从它自己那个文件夹读起，当前也是它。

    以前这里要把清单写进「这个文件夹那一课」的账本，还要在老师文件夹里
    建一个笔记目录——软件现在只认桌上摊着哪些文件，一个字不落盘（D13/D20）。
    """
    from digital_human import materials

    home = tmp_path / "这一课"
    home.mkdir()
    note = home / "教案.docx"
    note.write_bytes(b"x")

    session = Session()
    session.pin(str(note))
    panel = PrepPanel(1.0, session=session)
    panel.add([str(note)])

    assert Path(panel.folder()) == home.resolve()
    assert Path(panel._current_main() or "").name == "教案.docx"
    assert [Path(item).name for item in panel.paths()] == ["教案.docx"]
    assert not (home / materials.NOTE_DIR).exists(), "老师文件夹里不该再写任何东西"
    assert sorted(p.name for p in home.iterdir()) == ["教案.docx"]


def test_close_button_closes_but_still_reads_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点「关闭」和点窗外一个口径：框关掉，已经收下的文件照样读。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    left, top, width, height = panel._close_rect
    panel._click(left + width // 2, top + height // 2)

    assert panel.alive is False
    closed, job = panel.poll(10**6)
    assert closed is False and job is not None and job.mode == "prep"
    closed, _job = panel.poll(10**6)
    assert closed is True
    assert [Path(item).name for item in panel._session.materials] == ["7.2.pptx"]


# ---------- 放映锁课本：放映时跟着屏幕，不放映时老师自己点 ----------


def test_showing_locks_the_deck_to_the_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在放映时点别的行：拒绝。课本 = 屏幕那份，不然页码对不上。"""
    showing = tmp_path / "7.2.pptx"
    showing.write_bytes(b"x")
    other = tmp_path / "7.3.pptx"
    other.write_bytes(b"x")

    panel = PrepPanel(1.0, session=_session(showing, showing=True))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(other)])

    row = panel._rows[0]
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)

    assert Path(panel._current_main() or "").name == "7.2.pptx"   # 不许悄悄换课本
    assert Path(panel._payload().main).name == "7.2.pptx"     # 课本还是屏幕那份
    assert "跟着屏幕" in panel._note                          # 得说清楚为什么点不动


def test_switching_the_show_moves_the_deck_along(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """放映中换了课件：课本自动跟过去，手动选的让位。"""
    a = tmp_path / "7.2.pptx"
    a.write_bytes(b"x")
    b = tmp_path / "7.3.pptx"
    b.write_bytes(b"x")

    panel = PrepPanel(1.0, session=_session(a, showing=True))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(b)])
    assert Path(panel._current_main() or "").name == "7.2.pptx"

    panel._session.watch(str(b), showing=True)
    panel.refresh()

    assert Path(panel._current_main() or "").name == "7.3.pptx"


def test_stopping_the_show_returns_the_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停止放映：锁抬了，点哪行是哪份。"""
    a = tmp_path / "7.2.pptx"
    a.write_bytes(b"x")
    b = tmp_path / "7.3.pptx"
    b.write_bytes(b"x")

    panel = PrepPanel(1.0, session=_session(a, showing=True))
    panel._measure()
    panel._window = _FakeWindow()
    panel.add([str(b)])
    panel._session.watch(None, showing=False)
    panel.refresh()

    row = panel._rows[0]
    left, top, width, height = row.rect
    panel._click(left + width // 2 - 40, top + height // 2)
    _apply_focus(panel)

    assert Path(panel._current_main() or "").name == "7.3.pptx"


def test_close_button_lives_in_the_top_right_corner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关闭在右上角（标准窗口位置），底部只留「取消 / 再试一次」——批量清空已砍。"""
    panel = _panel_with_fake_window(tmp_path, monkeypatch)
    left, top, width, height = panel._close_rect
    assert top < 40                                           # 在标题行那一带

    panel._click(left + width // 2, top + height // 2)

    assert panel.alive is False
    assert [Path(item).name for item in panel._session.materials] == ["7.2.pptx"]
