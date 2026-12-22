from __future__ import annotations

import os
import pathlib
import threading
import time
import uuid
from types import SimpleNamespace

from digital_human import config
from digital_human.avatar.scene import Scene, fit_text
from digital_human.bar import ChatBar
from digital_human.config import Settings
from digital_human.pet import (
    MARGIN_X,
    MARGIN_Y,
    NO_DECK,
    OVERRIDE_HOLD_MAX_S,
    STATE_ALIAS,
    FileLatch,
    PetWindow,
    acquire_single_instance,
    clamp_to_screen,
    drag_pose,
    face_for_tone,
    first_face,
    start_position,
    status_label,
)


def test_live_mode_labels_unchanged() -> None:
    # 没有课件也能问，所以这句话从"先打开 PPT 课件"改成标模式，不是拦人；
    # 现在更进一步，直接告诉老师课件可以从哪儿来（拖给小人 / 右键投课件）
    assert status_label(state="idle", page=None, has_file=False, showing=False) == (
        NO_DECK,
        "dim",
    )
    # 千问那句判语：F5 是说明书语言，"等你开讲"是助教语言
    assert status_label(state="idle", page=None, has_file=True, showing=False) == (
        "等你开讲",
        "dim",
    )
    assert status_label(state="idle", page=3, has_file=True, showing=True) == (
        "第 3 页",
        "dim",
    )
    assert status_label(state="listening", page=3, has_file=True, showing=True) == (
        "正在听…",
        "ink",
    )
    # "正在说…"这一档没有了：它开口时那行显示的是它说的话
    assert status_label(state="speaking", page=3, has_file=True, showing=True) == (
        "第 3 页",
        "dim",
    )


def test_card_names_the_deck_with_page_so_the_teacher_knows_which_one() -> None:
    """双开两份课件时只报页码会认错课件：名字要带上，长名字中间省略。"""
    from digital_human.avatar.scene import fit_text_middle

    short = "2024春三年级数学公开课.pptx"
    text, _ = status_label(
        state="idle", page=12, has_file=True, showing=True, deck=short,
    )
    assert text == f"{short} · 第 12 页"

    long_name = "2024学年第一学期三年级数学组第十二周公开课最终定稿.pptx"
    text, _ = status_label(
        state="idle", page=12, has_file=True, showing=True, deck=long_name,
    )
    assert text == f"{fit_text_middle(long_name, 260, 12)} · 第 12 页"
    assert "…" in text and text.endswith(" · 第 12 页")


def test_the_fitted_deck_name_is_measured_only_once() -> None:
    """同一个长文件名反复进状态行：截短结果要缓存，不能每次都量二十来遍宽度。"""
    from digital_human.avatar.scene import fit_text_middle

    fit_text_middle.cache_clear()
    name = "AlexNet 拿下 ImageNet（ILSVRC2012）冠军，现代深度学习的起点.md"
    first = fit_text_middle(name, 260, 12)
    second = fit_text_middle(name, 260, 12)
    assert first == second
    assert fit_text_middle.cache_info().hits >= 1


def test_editing_page_says_edit_so_the_number_is_not_mistaken_for_a_show_page() -> None:
    """编辑窗口的页码含隐藏页，必须带“编辑”二字，别让老师以为是放映页。"""
    assert status_label(state="idle", page=4, has_file=True, showing=False) == (
        "编辑 · 第 4 页",
        "dim",
    )


def test_tone_maps_to_the_face_assets() -> None:
    """语气标签有脸就换，没有就保持原样；素材里只有 happy/sad 两张。"""
    assert face_for_tone("鼓励") == "happy"
    assert face_for_tone("提醒") == "sad"
    assert face_for_tone("讲解") is None
    assert face_for_tone("") is None


def test_tone_event_is_remembered_until_the_answer_stops() -> None:
    """语气到手先记着，等说完再露脸；说话途中不能切走说话帧，否则嘴不动。"""
    pet = object.__new__(PetWindow)
    pet._face = ""
    pet._face_until = 0.0
    pet._state = "thinking"
    pet._handle({"type": "tone", "tone": "鼓励"})
    assert pet._face == "happy"
    assert pet._face_until == 0.0


def test_a_new_question_clears_the_old_face() -> None:
    """上一轮的鼓励脸不能借下一轮再冒出来：新一轮先清掉，等新语气重新给。"""
    pet = object.__new__(PetWindow)
    pet._face = "happy"
    pet._face_until = 999.0
    pet._state = "idle"
    pet._paint_status = lambda: None  # type: ignore[method-assign]
    pet._handle({"type": "state", "state": "thinking"})
    assert pet._face == ""
    assert pet._face_until == 0.0


def test_the_no_prep_notice_is_skipped_while_auto_prep_is_queued() -> None:
    """刚拖进来、两秒后就要自动备课：别先闪一句「这一课没备课」再被「准备好了」顶掉。"""
    pet = object.__new__(PetWindow)
    pet._notice = ""
    pet._notice_until = 0.0
    pet._bar = None

    class _Panel:
        waiting_for_turn = True

    pet._prep_panel = _Panel()
    pet._handle({"type": "notice", "message": "这一课没备课 · 共 7 页"})
    assert pet._notice == "", "排着自动备课时不该闪「没备课」"

    pet._prep_panel.waiting_for_turn = False
    pet._handle({"type": "notice", "message": "这一课没备课 · 共 7 页"})
    assert pet._notice == "这一课没备课 · 共 7 页", "真没备课时照常说"


def test_repeating_the_same_state_does_not_repaint_the_status_row() -> None:
    """一秒钟几百个「说话中」事件：状态没变就跳过重算文件名宽度，否则界面被拖死。"""
    pet = object.__new__(PetWindow)
    pet._state = "speaking"
    pet._face = ""
    pet._face_until = 0.0
    pet._bar = None
    painted: list[int] = []
    pet._paint_status = lambda: painted.append(1)  # type: ignore[method-assign]

    pet._handle({"type": "state", "state": "speaking"})
    assert painted == [], "同一个状态不许再重画"

    pet._handle({"type": "state", "state": "idle"})
    assert painted == [1], "状态真变了得重画"


def test_second_pet_is_refused_within_the_same_session() -> None:
    """双击两次不该出现两个小人叠在一起说话。

    互斥量用登录会话隔离（Local\\），名字里带随机串只是为了让这条用例
    不和真跑着的桌宠撞上，可以反复执行。
    """
    name = f"Local\\DigitalHumanPetTest-{uuid.uuid4()}"
    assert acquire_single_instance(name) is True
    try:
        assert acquire_single_instance(name) is False
    finally:
        import ctypes

        import digital_human.pet as pet_module

        if pet_module._mutex_handle:
            ctypes.windll.kernel32.CloseHandle(pet_module._mutex_handle)
            pet_module._mutex_handle = None


# ---------- 课件文件防抖：切页动画/COM 忙不能当“课件关闭” ----------


def test_file_latch_keeps_lesson_when_one_read_fails() -> None:
    """一次读不到只是打个嗝：课件还在，界面不能撤。"""
    latch = FileLatch()
    assert latch.update(r"C:\课\a.pptx") == (True, r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(r"C:\课\a.pptx") == (False, r"C:\课\a.pptx")


def test_file_latch_closes_only_after_three_misses() -> None:
    """连续三次（0.4 秒一轮，约 1.2 秒）读不到，才认课件真关了。"""
    latch = FileLatch()
    latch.update(r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(None) == (True, None)


def test_file_latch_switches_to_another_lesson_immediately() -> None:
    """老师换了一份课件：立刻切，不用等三次。"""
    latch = FileLatch()
    latch.update(r"C:\课\a.pptx")
    assert latch.update(r"C:\课\b.pptx") == (True, r"C:\课\b.pptx")


def test_file_latch_recovers_before_timeout_without_flapping() -> None:
    """读不到一下又回来了：一直认原来的课件，不撤也不重复上报；重新计数。"""
    latch = FileLatch()
    latch.update(r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(r"C:\课\a.pptx") == (False, r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(None) == (False, r"C:\课\a.pptx")
    assert latch.update(None) == (True, None)


def test_file_latch_nothing_open_never_reports() -> None:
    """从头到尾没开课件：不用反复上报“还是没课件”。"""
    latch = FileLatch()
    assert latch.update(None) == (False, None)
    assert latch.update(None) == (False, None)
    assert latch.update(None) == (False, None)


class _VoiceSpy:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.folders: list[str] = []

    def reuses(self, path: str) -> bool:
        return False

    def attach_lesson_file(self, path: str) -> None:
        self.calls.append(path)

    def attach_lesson_folder(self, folder: str) -> None:
        self.folders.append(folder)


def _pet_for_prepared(showing: bool, file: str | None) -> PetWindow:
    pet = object.__new__(PetWindow)
    pet._voice = _VoiceSpy()
    pet._showing = showing
    pet._file = file
    return pet


def test_prepared_lesson_attaches_when_nothing_is_presenting() -> None:
    """没人在放映：选完课件立刻挂上，不用为了问一句再去开 PowerPoint。"""
    deck = r"C:\课\本课.pptx"
    pet = _pet_for_prepared(showing=False, file=None)
    pet._apply_prepared(deck)
    assert pet._voice.calls == [deck]


def test_prepared_lesson_does_not_steal_a_different_presentation() -> None:
    """正在放映另一份：只装资料，不抢主件。"""
    pet = _pet_for_prepared(showing=True, file=r"C:\课\正在放.pptx")
    pet._apply_prepared(r"C:\课\刚选的.pptx")
    assert pet._voice.calls == []


def test_prepared_lesson_refreshes_the_same_presentation() -> None:
    """放映的正是刚备的这份：交给挂载入口，按文件指纹决定要不要重读。"""
    deck = r"C:\课\本课.pptx"
    pet = _pet_for_prepared(showing=True, file=deck)
    pet._apply_prepared(deck)
    assert pet._voice.calls == [deck]


class _LessonSpy:
    """课件 6 张、第 2 和第 5 张隐藏：张号 1..6，放映只剩 4 张。"""

    def page_for_edit(self, page: int | None) -> int | None:
        return page if page in range(1, 7) else None

    def page_for_show(self, position: int | None) -> int | None:
        return {1: 1, 2: 3, 3: 4, 4: 6}.get(position or 0)


class _VoiceWithLesson:
    def __init__(self) -> None:
        self.lesson = _LessonSpy()


def test_page_for_answer_uses_the_slide_number_while_editing() -> None:
    """编辑第 4 页就是课件第 4 张，不用再换算一次。"""
    pet = object.__new__(PetWindow)
    pet._page = 4
    pet._showing = False
    pet._voice = _VoiceWithLesson()
    assert pet._page_for_answer() == 4


def test_page_for_answer_answers_hidden_slides_while_editing() -> None:
    """停在隐藏页（第 5 张）：备课时常翻它，问它就该答第 5 张。"""
    pet = object.__new__(PetWindow)
    pet._page = 5
    pet._showing = False
    pet._voice = _VoiceWithLesson()
    assert pet._page_for_answer() == 5


def test_page_for_answer_maps_the_show_position_to_the_slide_number() -> None:
    """放映第 4 页是课件第 6 张——第 2、5 张藏起来了，两个号对不上。"""
    pet = object.__new__(PetWindow)
    pet._page = 4
    pet._showing = True
    pet._voice = _VoiceWithLesson()
    assert pet._page_for_answer() == 6



def test_saved_position_is_restored_when_still_on_screen() -> None:
    x, y = start_position(500, 300, (1920, 1080), (800, 400), virtual=(0, 0, 1920, 1080))
    assert (x, y) == (800, 400)


def test_first_run_lands_in_the_bottom_right_corner() -> None:
    x, y = start_position(500, 300, (1920, 1080), None)
    assert (x, y) == (1920 - 500 - MARGIN_X, 1080 - 300 - MARGIN_Y)


def test_position_from_a_removed_monitor_falls_back_to_the_corner() -> None:
    """拔掉副屏后旧坐标落在不存在的屏幕上，照搬会让老师以为程序没启动。"""
    saved = (5000, 5000)
    got = start_position(500, 300, (1920, 1080), saved, virtual=(0, 0, 1920, 1080))
    assert got == (1920 - 500 - MARGIN_X, 1080 - 300 - MARGIN_Y)


def test_position_on_a_left_hand_monitor_is_kept() -> None:
    """左边那块副屏的坐标是负数——不能把"负"误判成"跑出屏幕外"。"""
    got = start_position(500, 300, (1920, 1080), (-1800, 200), virtual=(-1920, 0, 3840, 1080))
    assert got == (-1800, 200)


def test_clamp_to_screen_keeps_the_pet_inside_the_desktop() -> None:
    virtual = (0, 0, 1920, 1080)
    assert clamp_to_screen(-500, 200, 200, 300, virtual) == (0, 200)
    assert clamp_to_screen(5000, 5000, 200, 300, virtual) == (1720, 780)
    assert clamp_to_screen(300, -100, 200, 300, virtual) == (300, 0)


def test_dragging_the_pet_cannot_leave_the_desktop(monkeypatch) -> None:
    """拖出桌面边缘就停在边上，可见身体不能出桌面（防拖丢缺陷 D12 + 决策台账 D37）。"""
    import digital_human.pet as pet_module

    scene = Scene((100, 150), 2.0)
    lay = scene.place(1.0)
    body_left = (scene.width - lay.avatar[0]) // 2
    pet = object.__new__(PetWindow)
    pet._scene = scene
    pet._lay = lay
    pet._press_at = (10, 10)
    pet._pressing = False
    pet._drag_moved = False
    pet._bar = None
    moves: list[tuple[int, int]] = []
    pet._win = SimpleNamespace(
        x=0, y=0, width=scene.width, height=scene.height,
        move=lambda x, y: moves.append((x, y)),
    )
    monkeypatch.setattr(pet_module, "cursor_pos", lambda: (-400, 50))
    monkeypatch.setattr(pet_module, "virtual_screen_rect", lambda: (0, 0, 1920, 1080))

    pet._on_move(0, 0)

    assert len(moves) == 1
    mx, my = moves[0]
    assert mx + body_left == 0          # 小人的左边贴桌面左沿（而不是透明外框贴左沿）
    assert mx + body_left + lay.avatar[0] <= 1920
    assert my + lay.avatar_top >= 0     # 小人的顶部仍在桌面内
    assert my + lay.avatar_top + lay.avatar[1] <= 1080


def test_body_clamp_lets_crown_reach_screen_top_and_keeps_body_inside() -> None:
    """默认缩放的大透明画布不再卡顶/左右：可见身体能贴到桌面边（决策台账 D37）。"""
    scene = Scene((238, 317), 2.0)
    lay = scene.place(1.0)
    left = (scene.width - lay.avatar[0]) // 2
    top = lay.avatar_top
    body = (left, top, left + lay.avatar[0], top + lay.avatar[1])
    virtual = (0, 0, 1920, 1080)
    assert scene.height > 600 and top > 300      # 坐实有透明空边的场景，防假通过

    # 往上推到屏幕顶：外框 y 允许为负，小人图层顶正好贴在 y=0
    gx, gy = clamp_to_screen(1096, -5000, scene.width, scene.height, virtual, body=body)
    assert (gx, gy) == (1096, -top)
    assert gy + top == 0
    # 往下、左、右推到头：可见身体四边都不出桌面
    assert clamp_to_screen(1096, 5000, scene.width, scene.height, virtual, body=body)[1] == (
        1080 - body[3]
    )
    assert clamp_to_screen(-5000, 100, scene.width, scene.height, virtual, body=body)[0] == -left
    right_x = clamp_to_screen(5000, 100, scene.width, scene.height, virtual, body=body)[0]
    assert right_x + body[2] == 1920

    # 左侧负坐标副屏：按同一块虚拟桌面夹，不误拽回主屏
    vx, vy, vw, vh = -1920, 0, 3840, 1080
    side_x, side_y = clamp_to_screen(-5000, -5000, scene.width, scene.height, (vx, vy, vw, vh), body=body)
    assert side_x == vx - left
    assert side_y == vy - top


def test_drag_from_stuck_top_reaches_top_via_pet_and_bar_paths(monkeypatch) -> None:
    """复刻线上现场（外框在 x=1096, y=0）：拖小人和拖条两条路都能继续往上（决策台账 D37）。"""
    import digital_human.pet as pet_module

    scene = Scene((238, 317), 2.0)
    lay = scene.place(1.0)
    monkeypatch.setattr(pet_module, "virtual_screen_rect", lambda: (0, 0, 1920, 1080))

    # 路径一：抓着小人的身体往上推，连头顶透明区也不拦
    moves: list[tuple[int, int]] = []
    win = SimpleNamespace(x=1096, y=0, width=scene.width, height=scene.height)
    win.move = lambda nx, ny: (moves.append((nx, ny)), setattr(win, "x", nx), setattr(win, "y", ny))
    followed: list[tuple[int, int, int, int]] = []
    pet = object.__new__(PetWindow)
    pet._scene, pet._lay, pet._win = scene, lay, win
    pet._bar = SimpleNamespace(follow=lambda *args: followed.append(args))
    pet._pressing, pet._drag_moved = False, False
    # 在帽子位置（窗口内 y≈340）按下：屏幕光标 (1200, 340)，偏移 (104, 340)
    pet._press_at = (104, 340)

    monkeypatch.setattr(pet_module, "cursor_pos", lambda: (1200, 330))
    pet._on_move(0, 0)          # 先往上一小段，应越过旧上限 y=0 变成负值
    assert pet._win.y < 0

    monkeypatch.setattr(pet_module, "cursor_pos", lambda: (1200, 50))
    pet._on_move(0, 0)          # 中途推到哪里跟到哪里（图层顶在 y=35，无粘滞）
    assert pet._win.y == 50 - 340

    monkeypatch.setattr(pet_module, "cursor_pos", lambda: (1200, 0))
    pet._on_move(0, 0)          # 鼠标推到屏幕顶 y=0：小人图层顶贴 y=0，身体不出屏
    assert pet._win.y == -lay.avatar_top
    assert followed[-1][:2] == (pet._win.x, pet._win.y)

    # 路径二：拖底下那条带动小人，从 y=0 也能往上到同一位置
    pet._bar_origin = None
    pet._win.x, pet._win.y = 1096, 0
    saved: list[tuple[int, int]] = []
    pet._save_position = lambda: saved.append((pet._win.x, pet._win.y))
    pet._drag_by(0, -800)
    assert pet._win.y == -lay.avatar_top
    pet._drag_done()
    assert pet._bar_origin is None
    assert saved == [(pet._win.x, pet._win.y)]


def test_body_clamped_extreme_positions_survive_start_position_restore() -> None:
    """所有新允许的贴边位置（含负外框坐标、各缩放档）重启后原样还原，不被当丢屏弹回右下角。"""
    scene = Scene((238, 317), 2.0)
    virtual = (0, 0, 1920, 1080)
    for scale in (0.6, 1.0, 1.5, 2.0):
        lay = scene.place(scale)
        left = (scene.width - lay.avatar[0]) // 2
        top = lay.avatar_top
        body = (left, top, left + lay.avatar[0], top + lay.avatar[1])
        extremes = [
            clamp_to_screen(-99999, -99999, scene.width, scene.height, virtual, body=body),
            clamp_to_screen(99999, -99999, scene.width, scene.height, virtual, body=body),
            clamp_to_screen(-99999, 99999, scene.width, scene.height, virtual, body=body),
            clamp_to_screen(99999, 99999, scene.width, scene.height, virtual, body=body),
        ]
        for pos in extremes:
            got = start_position(scene.width, scene.height, (1920, 1080), pos, virtual=virtual)
            assert got == pos, f"scale={scale} 边界位置 {pos} 重启被改成了 {got}"


def test_long_question_is_cut_to_the_real_pixel_width() -> None:
    """问了一大段话时卡片不能把字溢出胶囊，也不能按字数硬砍（中英文宽度差一倍）。"""
    text = "这道题为什么选B能不能再讲一遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍遍"
    cut = fit_text(text, 200, 12)
    assert cut.endswith("…")
    assert fit_text(text, 200, 12) == cut
    from digital_human.avatar.scene import font

    assert font(12).getlength(cut) <= 200
    assert fit_text("第 3 页", 200, 12) == "第 3 页"


def test_menu_keeps_only_the_entries_the_chat_box_cannot_replace() -> None:
    """课堂动作全部归聊天框和拖拽，右键只留维护动作。

    这一课的资料走拖拽、打字和命令走脚下的输入条，
    右键里不再各留一份——同一个动作有两个入口，老师就得猜哪个才算数。
    文字也不能被菜单框裁掉。

    2026-11-02：「备课…」也撤掉了——拖入自动备课，框由拖入和「+N」打开，
    清单管理走 `/清空` 和标签。

    2026-11-05（OPT-2026-11-05）：「班级…」整条撤——本班记忆会把一个班的事灌进
    另一个班的每一轮上下文，班级壳砍掉后它几乎什么都不剩。右键这张表定死三件事。
    """
    from digital_human.avatar.scene import font
    from digital_human.pet import PetWindow
    from digital_human.ui import MENU_FONT_PX, MENU_ITEM_H, MENU_PAD, MENU_WIDTH

    rows = PetWindow._menu_items()
    labels = {label for label, _action in rows if label}
    actions = {action for _label, action in rows if action}
    assert not actions & {"ask_text", "roll_call", "quiet", "beckon", "prep"}
    assert not any(str(action).startswith("class") for action in actions)
    for gone in ("这一课的资料…", "也可以直接拖给我", "打字提问…", "点个名",
                 "安静一下", "请一位同学", "备课…", "班级…"):
        assert gone not in labels
    assert labels == {"设置…", "关于", "检查更新…", "退出"}, "右键只剩这几件事，多一行就是验收没过"
    assert all(action != "refs" for _label, action in rows)
    # 状态音归设置页「数字人」那页（一处定义），右键不再放第二个开关：
    # 两条路改同一个值，迟早出现"右键说开、设置里关着"的分裂。
    assert not any(action == "sound" for _label, action in rows)
    assert not any(label.startswith("状态音") for label in labels)
    # 和 PopupMenu._paint 的落笔位置一致：左侧 pad + 半行高，右侧留 pad
    room = MENU_WIDTH - MENU_PAD - (MENU_PAD + MENU_ITEM_H // 2)
    for label, _action in rows:
        if label:
            assert font(MENU_FONT_PX).getlength(label) <= room, label


def test_double_open_adds_only_the_switch_deck_row() -> None:
    """双开两份课件时，菜单只在最上面多一行「改用」，别的一律不变。"""
    from digital_human.pet import PetWindow

    rows = PetWindow._menu_items("/tmp/函数的极限.pptx")
    labels = [label for label, _action in rows if label]

    assert labels == ["改用《函数的极限.pptx》", "设置…", "关于", "检查更新…", "退出"]
    assert rows[0][1].endswith("/函数的极限.pptx")


def test_startup_storage_fallback_is_shown_to_the_teacher(monkeypatch) -> None:
    """底层发现 Key 换地方还不够：启动时必须真的弹给老师看。"""
    import digital_human.pet as pet_module
    import digital_human.update as update_module

    shown: list[str] = []
    monkeypatch.setattr(pet_module, "message_box", lambda hwnd, text, title, **kw: shown.append(text))
    monkeypatch.setattr(pet_module, "data_location_notice", lambda: "设置和 Key 在这台电脑")
    monkeypatch.setattr(update_module, "take_update_notice", lambda: None)
    pet = object.__new__(PetWindow)

    pet._report_startup_notices(123)

    assert shown == ["设置和 Key 在这台电脑"]


def test_update_check_in_source_mode_explains_not_for_source(monkeypatch) -> None:
    """源码运行没有成品 exe 可替换：点「检查更新…」要说清楚，不真去下载。"""
    import digital_human.pet as pet_module

    pet = object.__new__(PetWindow)
    pet._updating = False
    pet._win = SimpleNamespace(hwnd=1)
    calls: list[tuple] = []
    monkeypatch.setattr(pet_module, "message_box", lambda *args, **kwargs: calls.append(args) or True)

    pet._start_update_check()

    assert calls and "源码" in calls[0][1]
    assert pet._updating is False


def test_update_available_asks_before_download_and_cancel_restores(monkeypatch) -> None:
    """发现新版本要先问老师；点取消不下载，并且能再次检查。"""
    import digital_human.pet as pet_module

    asked: list[tuple] = []
    notices: list[str] = []
    monkeypatch.setattr(
        pet_module, "message_box",
        lambda hwnd, text, title, warn=False, confirm=False: asked.append((text, confirm)) or False,
    )
    pet = object.__new__(PetWindow)
    pet._updating = True
    pet._win = SimpleNamespace(hwnd=1)
    pet._show_notice = lambda text, **_kwargs: notices.append(text)  # type: ignore[method-assign]

    class _Info:
        version = "0.2.0"

    pet._on_update_event(("available", _Info()))

    assert asked and "v0.2.0" in asked[0][0] and asked[0][1] is True
    assert pet._updating is False
    assert any("取消" in message for message in notices)


def test_update_error_message_is_shown_once(monkeypatch) -> None:
    """更新失败只显示一条完整原因，不许把"检查网络后再试"再说一遍。"""
    import digital_human.pet as pet_module

    shown: list[str] = []
    monkeypatch.setattr(pet_module, "message_box", lambda hwnd, text, title, **kw: shown.append(text) or True)
    pet = object.__new__(PetWindow)
    pet._win = SimpleNamespace(hwnd=1)
    pet._updating = True

    pet._on_update_event(("error", "连不上更新服务器，检查网络后再试。"))

    assert shown == ["更新没成功：连不上更新服务器，检查网络后再试。"]
    assert pet._updating is False


def test_update_progress_and_restart_schedule_quit() -> None:
    """下载进度要显示在脚下；装好后排退出，让更新脚本接手替换并重启。"""
    pet = object.__new__(PetWindow)
    pet._win = SimpleNamespace(hwnd=1)
    pet._quit_at = 0.0
    notices: list[str] = []
    pet._show_notice = lambda text, **_kwargs: notices.append(text)  # type: ignore[method-assign]

    pet._on_update_event(("progress", 40))
    pet._on_update_event(("restart", None))

    assert any("40%" in message for message in notices)
    assert pet._quit_at > 0.0


def test_recognition_failure_opens_the_typing_box() -> None:
    pet = object.__new__(PetWindow)
    pet._ask_box = None
    opened: list[str] = []
    pet._open_ask_box = lambda hint="": opened.append(hint)  # type: ignore[method-assign]

    pet._handle({"type": "ask", "hint": "没听清？在这儿打字问也一样。"})

    assert opened == ["没听清？在这儿打字问也一样。"]


def test_typed_question_goes_in_with_the_page_on_screen() -> None:
    pet = object.__new__(PetWindow)

    class _Box:
        """识别失败那张卡片可能也还开着（关掉它但不还焦点，人在输入框里连着问）。"""

        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    box = _Box()
    pet._ask_box = box
    pet._page = 7
    pet._showing = True

    class _Voice:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int | None]] = []
            self.lesson = None      # 还没挂课件：页码原样用

        def ask_text(self, text: str, page: int | None) -> None:
            self.calls.append((text, page))

    voice = _Voice()
    pet._voice = voice
    pet._submit_typed("  这页重点是什么？ ")

    assert pet._ask_box is None
    assert box.closed, "卡片还开着就得关掉：丢引用会留一扇没人管的窗在屏幕上"
    assert voice.calls == [("这页重点是什么？", 7)]


def test_holding_the_mic_takes_the_key_back_from_the_typing_box(monkeypatch) -> None:
    """识别失败弹出的框不能把麦克风占死：按麦那一刻先收框、再开录。"""
    import digital_human.pet as pet_module

    pet = object.__new__(PetWindow)
    pet._settings = Settings(mock=True)
    pet._dialog = None
    pet._menu = None
    pet._refs_panel = None
    pet._hot_down = False
    pet._hot_from = 0.0

    class _Box:
        alive = True

        def __init__(self) -> None:
            self.dismissed = False

        def dismiss(self) -> None:
            self.dismissed = True
            self.alive = False

    box = _Box()
    pet._ask_box = box
    pressed: list[str] = []
    pet._press = lambda: pressed.append("press")          # type: ignore[method-assign]
    pet._release = lambda: pressed.append("release")      # type: ignore[method-assign]
    monkeypatch.setattr(pet_module, "key_down", lambda vk: True)
    monkeypatch.setattr(pet_module, "mods_down", lambda mods: True)

    pet._poll_hotkey(10.0)

    assert box.dismissed
    assert pet._ask_box is None
    assert pressed == ["press"]


def test_typing_box_keeps_the_keys_when_the_mic_is_not_pressed(monkeypatch) -> None:
    """别的键照旧留给输入框：老师正在打字，不能一碰键盘就把框收走。"""
    import digital_human.pet as pet_module

    pet = object.__new__(PetWindow)
    pet._settings = Settings(mock=True)
    pet._dialog = None
    pet._menu = None
    pet._refs_panel = None
    pet._hot_down = False
    pet._hot_from = 0.0

    class _Box:
        alive = True

        def __init__(self) -> None:
            self.dismissed = False

    box = _Box()
    pet._ask_box = box
    pressed: list[str] = []
    pet._press = lambda: pressed.append("press")          # type: ignore[method-assign]
    pet._release = lambda: pressed.append("release")      # type: ignore[method-assign]
    monkeypatch.setattr(pet_module, "key_down", lambda vk: False)
    monkeypatch.setattr(pet_module, "mods_down", lambda mods: False)

    pet._poll_hotkey(10.0)

    assert not box.dismissed
    assert pet._ask_box is box
    assert pressed == []


def test_deep_style_and_rate_take_effect_right_away() -> None:
    """深度回答/语速保存后要立刻生效：设置进运行配置、语音管线重启。

    2026-10-25 踩过：replace() 漏了这两个字段，保存只写了磁盘——
    运行中还是旧配置，重开设置窗开关又弹回去，看起来就是"保存不了"。
    """
    from digital_human.pet import PetWindow

    pet = PetWindow.__new__(PetWindow)
    pet._settings = Settings(mock=True)
    pet._hot_down = True
    restarted: list[bool] = []
    pet._restart_voice = lambda: restarted.append(True)  # type: ignore[method-assign]
    pet._show_notice = lambda message: None  # type: ignore[method-assign]

    pet._apply_settings({"speech_rate": 1.1, "answer_style": "deep"})

    assert pet._settings.speech_rate == 1.1
    assert pet._settings.answer_style == "deep"
    assert restarted == [True]


def test_image_scan_switch_takes_effect_right_away() -> None:
    """勾上「识别课件图片」要真的生效：读课件那一步拿的是运行中的那份设置。

    以前只重读课件、不换管线：voice 手里还是旧设置（image_scan=False），
    重读一遍等于什么都没做，勾了照样不认图。
    """
    from digital_human.pet import PetWindow

    pet = PetWindow.__new__(PetWindow)
    pet._settings = Settings(mock=True)
    restarted: list[bool] = []
    pet._restart_voice = lambda: restarted.append(True)  # type: ignore[method-assign]
    pet._show_notice = lambda message: None  # type: ignore[method-assign]

    pet._apply_settings({"image_scan": True})

    assert pet._settings.image_scan is True
    assert restarted == [True]

    pet._apply_settings({"vision_model": "qwen3.8-vl-flash"})
    assert pet._settings.vision_model == "qwen3.8-vl-flash"
    assert restarted == [True, True]


def test_sound_switch_takes_effect_without_a_restart() -> None:
    """设置页关掉状态音要当场安静：右键那条删掉后，这里是它唯一的开关。

    以前它只写进配置文件，音效组件手里还是启动时的旧值——老师改完照样响，
    以为没存上，只能重启。这条锁住"保存即同步"。
    """
    from digital_human.pet import PetWindow

    pet = PetWindow.__new__(PetWindow)
    pet._settings = Settings(mock=True, sound=True)
    pet._sound = SimpleNamespace(enabled=True)
    pet._show_notice = lambda message: None  # type: ignore[method-assign]

    pet._apply_settings({"sound": False})

    assert pet._settings.sound is False
    assert pet._sound.enabled is False

    pet._apply_settings({"sound": True})
    assert pet._sound.enabled is True


class _FreshVoice:
    """刚重启起来的语音：手里还没有课件，只记下每次挂载请求。"""

    lesson = None

    def __init__(self) -> None:
        self.loaded: list[str] = []

    def reuses(self, path: str) -> bool:
        return False

    def attach_lesson_file(self, path: str) -> None:
        self.loaded.append(path)


class _OldVoice:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_voice_restart_remounts_current_lesson_when_voice_returns() -> None:
    """保存设置重启语音后要按会话当前重挂课件，不能退回通用模式（N1）。

    拖进来的文件从不写 `_pending_file`；以前 `voice_ready` 只看它，
    重启完新语音手里空着、会话却还是 ready——提问直接答成通用模式。
    """
    from digital_human.session import Session

    deck = r"D:\课\函数的极限.pptx"
    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._voice = _OldVoice()
    pet._pending_file = None
    pet._prep_waiting = None
    pet._paint_status = lambda: None        # type: ignore[method-assign]
    pet._boot = lambda: None                # type: ignore[method-assign]
    pet._sess().pin(deck)
    pet._sess().mark_loaded(deck, (1, 2, 3.0), object())

    pet._restart_voice()

    # 旧语音关掉后，会话先回到"没挂上"：重读好之前不能报就绪
    assert pet._voice is None
    assert pet._sess().status == "empty"
    assert pet._sess().path == deck         # 当前是谁不动

    fresh = _FreshVoice()
    pet._handle(("voice_ready", fresh))

    assert fresh.loaded == [deck]
    assert pet._sess().status == "loading"


def test_stale_pending_file_does_not_override_session_current() -> None:
    """旧的 `_pending_file` 不许盖掉会话当前：它只是上一份打开过的文件（N1）。"""
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._pending_file = r"D:\课\上一份.pptx"   # 旧的打开事件残留下来的
    pet._prep_waiting = None
    pet._paint_status = lambda: None        # type: ignore[method-assign]
    current = r"D:\课\现在这份.md"
    pet._sess().pin(current)
    pet._sess().mark_loaded(current, (1, 2, 3.0), object())

    fresh = _FreshVoice()
    pet._handle(("voice_ready", fresh))

    assert fresh.loaded == [current]
    assert pet._pending_file is None


def test_quit_still_works_when_every_frame_raises(monkeypatch) -> None:
    """每一帧都出错也不能让退出失灵：到点销毁窗口必须独立于 _frame（复查问题 31）。"""
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda message: None)
    pet = object.__new__(PetWindow)
    pet._fail_count = 0
    pet._fail_at = 0.0
    destroyed: list[int] = []
    pet._win = SimpleNamespace(destroy=lambda: destroyed.append(1))
    pet._close_ui = lambda: None  # type: ignore[method-assign]

    def broken_frame(now: float) -> None:
        raise RuntimeError("这一帧坏了")

    pet._frame = broken_frame  # type: ignore[method-assign]
    pet._quit_at = 10.0

    pet._tick(20.0)

    assert destroyed == [1], "每帧报错时退出被跳过了"
    assert pet._quit_at == 0.0
    assert pet._fail_count == 1


def test_no_key_quit_timer_is_not_pushed_back_every_frame() -> None:
    """没 Key 又关掉设置窗＝收工；这个倒计时只能排一次。

    2026-10-30 踩过：每帧都重排一次，退出时刻永远差 0.7 秒，
    右键退出和 /退出 都被无限延后，程序怎么都退不掉。
    """
    from digital_human.pet import BYE_HOLD_S

    pet = PetWindow.__new__(PetWindow)
    pet._waiting_key = True
    pet._waiting_setup = False
    pet._dialog = None
    pet._settings = Settings(api_key=None)
    pet._quit_at = 0.0

    pet._poll_waiting_key(100.0)
    assert pet._quit_at == 100.0 + BYE_HOLD_S

    pet._poll_waiting_key(100.06)   # 下一帧不能再往后推
    assert pet._quit_at == 100.0 + BYE_HOLD_S

    pet._quit_at = 200.0            # 右键退出排好的时刻也不能被覆盖
    pet._poll_waiting_key(150.0)
    assert pet._quit_at == 200.0

    pet._settings = Settings(api_key="sk-" + "a" * 32)
    pet._poll_waiting_key(300.0)
    assert pet._waiting_key is False


def test_broken_platform_name_does_not_schedule_quit() -> None:
    """平台名写错不是"没 Key"：设置窗关掉也不排收工，右键随时能重选。

    配置坏了却把程序关掉，老师就再也进不去设置页了——这正是要修的那个坑。
    """
    pet = PetWindow.__new__(PetWindow)
    pet._waiting_key = False
    pet._waiting_setup = True
    pet._dialog = None
    pet._settings = Settings(brain_platform="aliyun", voice_platform="aliyun",
                             api_key="sk-" + "a" * 32)
    pet._quit_at = 0.0

    pet._poll_waiting_key(100.0)
    assert pet._quit_at == 0.0          # 不排退出

    pet._settings = Settings(brain_platform="dashscope", voice_platform="dashscope",
                             api_key="sk-" + "a" * 32)  # 重选回一家认识的平台
    pet._poll_waiting_key(101.0)
    assert pet._waiting_setup is False


class _CountingVoice:
    def __init__(self) -> None:
        self.cancelled = 0

    def cancel(self) -> None:
        self.cancelled += 1


def _bare_pet(voice: _CountingVoice) -> PetWindow:
    pet = PetWindow.__new__(PetWindow)
    pet._voice = voice
    pet._pressing = False
    pet._press_at = None
    pet._drag_moved = False
    pet._plus_menu = None
    return pet


def test_losing_the_mouse_capture_mid_press_stops_listening() -> None:
    """按住麦时系统弹窗把鼠标抢走，松手那一刻永远收不到：必须自己收麦。"""
    voice = _CountingVoice()
    pet = _bare_pet(voice)
    pet._pressing = True
    pet._on_capture_lost()
    assert voice.cancelled == 1
    assert pet._pressing is False


def test_capture_lost_after_a_normal_release_does_not_cancel_again() -> None:
    """正常松手会先收麦再放捕获，那次捕获变化不能把下一句也取消了。"""
    voice = _CountingVoice()
    pet = _bare_pet(voice)
    pet._on_release(0, 0)
    pet._on_capture_lost()
    assert voice.cancelled == 0


def test_menu_opened_while_the_mic_is_held_lets_go(monkeypatch) -> None:
    """按着麦弹菜单：菜单盖住按钮，松手收不到，麦会一直开着。"""
    import digital_human.pet as pet_module

    class _FakeMenu:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def show_at(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(pet_module, "PopupMenu", _FakeMenu)
    voice = _CountingVoice()
    pet = _bare_pet(voice)
    pet._win = object()
    pet._dpi = 1.0
    pet._pressing = True
    pet._menu = None
    pet._refs_panel = None
    pet._prep_panel = None
    pet._menu_items = lambda other=None: ()  # type: ignore[method-assign]

    pet._on_menu()

    assert voice.cancelled == 1
    assert pet._pressing is False


# ---------- 往小人身上投课件 ----------


def _real_deck(path: pathlib.Path, text: str = "第 1 页") -> pathlib.Path:
    """真的能读的 pptx：能不能当当前按解析出的字算，假的空文件会被当“打不开”。"""
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(0, 0, 300, 120).text_frame.text = text
    prs.save(path)
    return path


def _pet_for_drops() -> PetWindow:
    """只带投递所需字段的桌宠：不开窗口、不起语音。"""
    pet = object.__new__(PetWindow)
    pet._file = None
    pet._prep_panel = None
    pet._dpi = 1.0
    pet._drop_hot = False
    pet._last_key = ("x",)
    pet._bounce_until = 0.0
    pet._face = ""
    pet._face_until = 0.0
    pet._intake_seq = 0
    pet._intake_done = 0
    pet._intake_held = {}
    import queue as _queue_module

    pet._queue = _queue_module.Queue()
    return pet


def _drop_now(pet: PetWindow, paths: list[str]) -> None:
    """投递：扫描在后台线程，测试里等它跑完、把结果交回界面线程那一步也做了。"""
    import queue as _queue

    pet._intake(list(paths))
    deadline = time.monotonic() + 5.0
    while True:
        try:
            event = pet._queue.get_nowait()
        except _queue.Empty:
            assert time.monotonic() < deadline, "后台扫描没在 5 秒内交回结果"
            time.sleep(0.01)
            continue
        if isinstance(event, tuple) and event[0] == "intaked":
            pet._apply_intake(event[1])
            return


def test_dropping_on_the_pet_opens_the_panel_with_the_files(
    tmp_path, monkeypatch
) -> None:
    """第一份能读的当课本，其余当资料；拒收的当场说人话，别静默丢。"""
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    deck = _real_deck(tmp_path / "7.2.pptx", "7.2")
    note = tmp_path / "教案.md"
    note.write_text("# 教案", encoding="utf-8")
    old = tmp_path / "老课件.ppt"
    old.write_bytes(b"x")

    pet = _pet_for_drops()
    seen: list[tuple] = []

    class FakePanel:
        alive = True

        def add(self, files, **kwargs):
            seen.append(("add", files, kwargs))

        def commit(self):
            seen.append(("commit",))

        def folder(self):
            return ""

        def say(self, _text):
            pass

    def open_panel(ask=None):
        seen.append(("ask", ask))
        return FakePanel()

    pet._open_prep_panel = open_panel  # type: ignore[method-assign]
    pet._show_notice = lambda message, limit=30: seen.append(("notice", message))  # type: ignore[method-assign]

    _drop_now(pet, [str(deck), str(note), str(old)])

    assert ("ask", None) in seen                       # 还没有课本：不问，第一份直接当课本
    added = next(entry[1] for entry in seen if entry[0] == "add")
    assert [pathlib.Path(item).name for item in added] == ["7.2.pptx", "教案.md"]
    notices = [entry[1] for entry in seen if entry[0] == "notice"]
    assert any("另存成 pptx" in text for text in notices)
    assert pet._bounce_until > 0                        # 收下了：笑脸轻弹一下
    assert pet._face == "happy"


def test_dropping_another_deck_while_one_is_showing_asks_the_teacher(
    tmp_path, monkeypatch
) -> None:
    """正放着 A 又拖来 B：这一问交给备课框，屏幕那份先不动。"""
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    current = _real_deck(tmp_path / "7.2.pptx", "7.2")
    other = _real_deck(tmp_path / "7.3.pptx", "7.3")

    pet = _pet_for_drops()
    pet._file = str(current)
    pet._showing = True                 # 正在放映：谁都不许替它做主
    pet._sess().watch(pet._file, pet._showing)   # 线上由 _handle 报，测试里补上
    pet._show_notice = lambda message, limit=30: None  # type: ignore[method-assign]

    seen: list[tuple] = []

    class FakePanel:
        alive = True

        def add(self, files, **kwargs):
            seen.append(("add", files, kwargs))

        def commit(self):
            seen.append(("commit",))

        def folder(self):
            return ""

    def open_panel(ask=None):
        seen.append(("ask", ask))
        return FakePanel()

    pet._open_prep_panel = open_panel  # type: ignore[method-assign]

    _drop_now(pet, [str(other)])

    _kind, added, kwargs = next(entry for entry in seen if entry[0] == "add")
    assert [pathlib.Path(item).name for item in added] == ["7.3.pptx"]
    assert pathlib.Path(str(pet._current_deck())).name == "7.2.pptx"   # 屏幕那份不动
    assert "ask" not in kwargs                        # 不再问"要不要换"
    assert "ask_forever" not in kwargs


def test_dragging_more_files_keeps_the_open_current(
    tmp_path, monkeypatch
) -> None:
    """编辑窗口开着 A、老师又拖进 B：只加资料，当前仍是 A。

    扁平规则（2026-11-02）：拖入不改当前；要换，点 B 的标签或打开它。
    """
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    current = _real_deck(tmp_path / "7.2.pptx", "7.2")
    other = _real_deck(tmp_path / "7.3.pptx", "7.3")

    pet = _pet_for_drops()
    pet._file = str(current)
    pet._showing = False
    pet._sess().watch(pet._file, pet._showing)   # 线上由 _handle 报，测试里补上
    pet._show_notice = lambda message, limit=30: None  # type: ignore[method-assign]

    seen: list[tuple] = []

    class FakePanel:
        alive = True

        def add(self, files, **kwargs):
            seen.append(("add", files, kwargs))

        def commit(self):
            seen.append(("commit",))

        def folder(self):
            return ""

    pet._open_prep_panel = lambda: FakePanel()  # type: ignore[method-assign]
    _drop_now(pet, [str(other)])

    _, added, kwargs = seen[0]
    assert pathlib.Path(str(pet._current_deck())).name == "7.2.pptx"   # 当前没被顶掉
    assert "ask" not in kwargs
    assert "收下 1 份" in (kwargs.get("note") or "")
    assert [pathlib.Path(item).name for item in added] == ["7.3.pptx"]


def test_prepared_deck_counts_as_current_even_with_no_window(
    tmp_path, monkeypatch
) -> None:
    """备过课但没开 PPT：这份仍是当前，拖来另一份只当资料，不再给「改用」芯片。"""
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    deck = _real_deck(tmp_path / "甲课件.pptx", "甲")
    other = _real_deck(tmp_path / "乙课件.pptx", "乙")

    pet = _pet_for_drops()
    pet._sess().mark_prepared(str(deck))
    pet._notice = None
    pet._state = "idle"
    pet._page = None
    pet._showing = False
    pet._settings = SimpleNamespace(mock=False)
    pet._show_notice = lambda message, limit=30: None  # type: ignore[method-assign]

    seen: list[tuple] = []

    class FakePanel:
        alive = True

        def add(self, files, **kwargs):
            seen.append(("add", files, kwargs))

        def commit(self):
            seen.append(("commit",))

        def folder(self):
            return ""

    pet._open_prep_panel = lambda: FakePanel()  # type: ignore[method-assign]
    _drop_now(pet, [str(other)])

    _, _added, kwargs = seen[0]
    assert pathlib.Path(str(pet._current_deck())).name == "甲课件.pptx"  # 当前不动
    assert "ask" not in kwargs
    assert "ask_forever" not in kwargs

    pet._paint_status()
    assert pet._text == "甲课件.pptx · 等你开讲"


def test_first_drop_on_an_empty_desk_becomes_the_current(tmp_path, monkeypatch) -> None:
    """开机是白纸：第一批拖进来的第一份就是当前（剧本 1「拖完就能问」）。"""
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    new = _real_deck(tmp_path / "本节.pptx", "本节")

    pet = object.__new__(PetWindow)
    pet._session = None
    pet._file = None
    pet._showing = False
    pet._show_notice = lambda message, limit=30: None  # type: ignore[method-assign]
    pet._refresh_tags = lambda: None                   # type: ignore[method-assign]
    pet._intake_seq = 0
    pet._intake_done = 0
    pet._intake_held = {}
    import queue as _q
    pet._queue = _q.Queue()

    class FakePanel:
        alive = True

        def add(self, files, **kwargs):
            pass

        def commit(self):
            pass

        def folder(self):
            return ""

    pet._open_prep_panel = lambda: FakePanel()  # type: ignore[method-assign]
    _drop_now(pet, [str(new)])

    assert pathlib.Path(str(pet._current_deck())).name == "本节.pptx"


def test_focus_job_moves_the_current_without_reprepping(tmp_path) -> None:
    """备课框点了行：只把当前挪过去，不重读整批资料。"""
    deck = _real_deck(tmp_path / "7.3.pptx", "7.3")
    pet = _pet_for_drops()
    focused: list[str] = []
    prepared: list[str] = []
    pet._voice = SimpleNamespace(
        reuses=lambda path: False,
        attach_lesson_file=focused.append,
        prepare=lambda *args, **kwargs: prepared.append("prepare"),
    )
    job = SimpleNamespace(
        mode="focus", main=str(deck), files=(str(deck),), folder=str(tmp_path)
    )

    pet._apply_prep(job)

    assert pathlib.Path(str(pet._current_deck())).name == "7.3.pptx"
    assert focused == [str(deck)]
    assert prepared == []


def test_prep_panel_opens_even_before_voice_is_ready(
    tmp_path, monkeypatch
) -> None:
    """语音还没起来也能收课件：文件先进清单，别让老师白拖一趟。"""
    import digital_human.prep_ui as prep_ui_module

    class FakePanel:
        alive = True

        def __init__(self, *args, **kwargs):
            pass

        def show_at(self):
            pass

    monkeypatch.setattr(prep_ui_module, "PrepPanel", FakePanel)
    pet = _pet_for_drops()
    pet._voice = None
    panel = pet._open_prep_panel()
    assert isinstance(panel, FakePanel)       # 门不再被语音挡住


def test_prep_job_without_voice_fails_honestly(tmp_path, monkeypatch) -> None:
    """语音没起来时点备课：框里明说并让重试，别把框晾在「备课中」。"""
    from types import SimpleNamespace

    pet = _pet_for_drops()
    pet._voice = None
    heard: list[tuple] = []

    class FakePanel:
        alive = True

        def finish(self, ok, message, cancelled=False):
            heard.append((ok, message))
            return True

    pet._prep_panel = FakePanel()
    job = SimpleNamespace(folder="", files=("a.md",), main="a.md", mode="prep")
    pet._apply_prep(job)
    assert heard and heard[0][0] is False
    assert "语音" in heard[0][1]                # 说的是语音的事，不是含糊的失败


# ---------- 双开：卡片说还开着谁，右键能改用 ----------


def test_other_deck_is_the_open_deck_that_is_not_in_use() -> None:
    """双开时活跃的那份未必是老师心里那份：要把另一份报出来，才能让他切。"""
    pet = object.__new__(PetWindow)
    pet._file = r"D:\课\7.3.pptx"
    pet._showing = True
    pet._sess().watch(pet._file, pet._showing)
    pet._open_now = (r"D:\课\7.3.pptx", r"D:\课\7.2.pptx")
    assert pet._other_deck() == r"D:\课\7.2.pptx"


def test_other_deck_skips_the_current_one_and_plain_materials() -> None:
    pet = object.__new__(PetWindow)
    pet._file = r"D:\课\7.3.pptx"
    pet._showing = True
    pet._sess().watch(pet._file, pet._showing)
    pet._open_now = (r"D:\课\7.3.pptx", r"D:\课\教案.md", r"D:\课\丙讲义.pdf")
    assert pet._other_deck() == r"D:\课\丙讲义.pdf"


def test_other_deck_is_none_when_only_one_is_open() -> None:
    pet = object.__new__(PetWindow)
    pet._file = r"D:\课\7.3.pptx"
    pet._showing = True
    pet._sess().watch(pet._file, pet._showing)
    pet._open_now = (r"D:\课\7.3.pptx",)
    assert pet._other_deck() is None


def test_menu_offers_switching_to_the_other_open_deck() -> None:
    items = PetWindow._menu_items(r"D:\课\7.2.pptx")
    assert ("改用《7.2.pptx》", r"deck:D:\课\7.2.pptx") in items


def test_card_says_another_deck_is_still_open() -> None:
    """只报页码会认错课件：双开时卡片必须点名另一份，老师才知道有得换。"""
    pet = object.__new__(PetWindow)
    pet._notice = None
    pet._state = "idle"
    pet._page = 3
    pet._settings = SimpleNamespace(mock=False)
    pet._file = r"D:\课\7.3.pptx"
    pet._showing = True
    pet._sess().watch(pet._file, pet._showing)
    pet._open_now = (r"D:\课\7.3.pptx", r"D:\课\7.2.pptx")
    pet._paint_status()
    assert pet._text == "7.3.pptx · 第 3 页 · 还开着《7.2.pptx》"


def test_voice_arriving_late_runs_the_waiting_prep() -> None:
    """语音迟到：那笔被挡下的备课要自己接着跑，不能等老师再点一次。

    早先语音没起来时只报一句「稍等几秒点再试一次」，点了还是失败——
    因为语音没就绪这件事并没有被记住。
    """
    pet = object.__new__(PetWindow)
    notices: list[str] = []
    pet._voice = None
    pet._prep_waiting = None
    pet._prep_panel = None
    pet._show_notice = lambda text, **_kw: notices.append(text)

    job = SimpleNamespace(folder="", files=("a.pptx",), main="a.pptx", mode="prep")
    pet._apply_prep(job)                       # 语音没起来：先攒着
    assert pet._prep_waiting is job
    assert notices and "自动接着备" in notices[0]

    ran: list[tuple[str, tuple[str, ...]]] = []

    class _Voice:
        def prepare(self, main: str, files=None, *, no_deck: bool = False) -> None:
            ran.append((main, tuple(files or ())))

    pet._voice = _Voice()                      # 语音就绪
    waited, pet._prep_waiting = pet._prep_waiting, None
    pet._apply_prep(waited)                    # 补跑那一笔
    assert ran == [("a.pptx", ("a.pptx",))]
    assert pet._prep_waiting is None


# ---------- 这节课的账：换课要散干净 ----------


def test_switching_decks_lets_go_of_the_old_one(tmp_path) -> None:
    """老师换课件上课：「改用」定的那份不许跟到下一节。

    这是老师真能感觉到的那个毛病——上一节把 A 定成课本，这一节讲 B，
    关掉 B 之后卡片还写着 A。
    """
    old = tmp_path / "上节.pptx"
    old.write_bytes(b"x")
    new = tmp_path / "本节.pptx"
    new.write_bytes(b"x")

    pet = object.__new__(PetWindow)
    pet._sess().pin(str(old))
    pet._file = str(old)
    pet._showing = True
    pet._sess().watch(str(old), True)
    assert pathlib.Path(str(pet._current_deck())).name == "上节.pptx"

    pet._file = str(new)               # 老师开了新课，正在放映
    pet._sess().watch(str(new), True)
    assert pathlib.Path(str(pet._current_deck())).name == "本节.pptx"

    pet._file = None                   # 下课关掉
    pet._showing = False
    pet._sess().watch(None, False)
    assert pathlib.Path(str(pet._current_deck())).name == "本节.pptx"  # 关窗不清当前


def test_reading_the_deck_does_not_change_the_lesson(tmp_path) -> None:
    """读卡片是纯读：不许顺手把窗口事实报进账本。

    以前 `_deck()` 里带了一句 `watch()`，于是画一帧卡片就可能判成"换课"，
    把这一课的锁和笔记清掉——读的地方改状态，这种 bug 事后极难查。
    """
    old = tmp_path / "上节.pptx"
    old.write_bytes(b"x")
    new = tmp_path / "本节.pptx"
    new.write_bytes(b"x")

    pet = object.__new__(PetWindow)
    pet._sess().pin(str(old))
    pet._file = str(new)               # 窗口里换了一份，但还没有事件报进来
    pet._showing = True

    for _ in range(3):
        assert pathlib.Path(str(pet._current_deck())).name == "上节.pptx"
    assert pet._sess().path == str(old)   # 锁没被偷偷清掉


def test_window_events_are_reported_to_the_session() -> None:
    """窗口事实只在事件里报一次：走到哪儿、放没放映、第几页。"""
    pet = object.__new__(PetWindow)
    pet._file = None
    pet._showing = False
    pet._page = None
    pet._pending_file = None
    pet._voice = None
    pet._paint_status = lambda: None       # type: ignore[method-assign]

    pet._handle(("file", r"D:\课\甲.pptx"))
    pet._handle(("page", 3, True))

    assert pet._sess().path == r"D:\课\甲.pptx"
    assert pet._sess().source == "show"
    assert pet._sess().showing is True
    assert pet._sess().page == 3


def test_switching_files_refreshes_the_tag_row_immediately() -> None:
    """换文件（打开/切换）时高亮当场跟过去，不等一秒的兜底刷新。"""
    pet = object.__new__(PetWindow)
    pet._file = None
    pet._showing = False
    pet._page = None
    pet._pending_file = None
    pet._voice = None
    pet._paint_status = lambda: None       # type: ignore[method-assign]
    seen: list = []
    pet._bar = SimpleNamespace(set_tags=seen.append, tick=lambda _now: None)

    pet._handle(("file", r"D:\课\甲.pptx"))

    assert seen                            # 当场刷了一次


def test_dragging_a_file_over_the_pet_uses_its_own_face() -> None:
    """拖着文件停在小人身上：待机时换成 drag_hover，讲话时不打断。"""
    assert drag_pose("idle", True) == "drag_hover"
    assert drag_pose("idle", False) == "idle"
    assert drag_pose("speaking", True) == "speaking"
    assert drag_pose("thinking", True) == "thinking"


def test_face_falls_back_through_the_candidates() -> None:
    """形象包是用户自己画的：缺哪张都正常，所以要按顺序挑包里真有的那张。"""
    have = {"idle", "happy", "drag_hover"}
    assert first_face(have, "take", "happy") == "happy"
    assert first_face(have, "take", "nod") == ""       # 一张都没有：不换脸
    assert first_face(set(), "idle") == ""


def test_transcribing_uses_the_thinking_face() -> None:
    """识别那一小段没有独立的脸，并进 thinking，别闪回待机。"""
    assert STATE_ALIAS["transcribing"] == "thinking"


def test_flash_does_nothing_when_the_pack_has_no_such_face() -> None:
    """半构造（单测）没有包：换脸要安静地什么都不做，不能炸。"""
    pet = object.__new__(PetWindow)
    pet._face = ""
    pet._face_until = 0.0

    pet._flash("sad")
    assert pet._face == ""

    pet._available = lambda: {"sad": ("x",)}
    pet._flash("nod", "sad", hold=1.0)
    assert pet._face == "sad"


# ---------- `/重来`：这一课真的空了 ----------


class _VoiceForgetSpy:
    """只记"有没有卸/重挂课件、说了什么"，不碰网络。"""

    def __init__(self) -> None:
        self.detached = 0
        self.attached: list[str] = []
        self.invalidated = 0
        self.spoken: list[str] = []

    def detach_lesson(self) -> None:
        self.detached += 1

    def invalidate_loaded(self) -> None:
        self.invalidated += 1

    def reuses(self, path: str) -> bool:
        return False

    def attach_lesson_file(self, path: str) -> None:
        self.attached.append(path)

    def speak(self, text: str) -> None:
        self.spoken.append(text)


def _pet_for_forget(tmp_path):
    """一只备好课的桌宠：笔记在 `session` 里（不落盘），课件在老师文件夹里。"""
    from digital_human.prep import PrepNote
    from digital_human.session import Session

    folder = tmp_path / "6.3 分数"
    folder.mkdir(parents=True)
    deck = folder / "6.3 分数.pptx"
    deck.write_bytes(b"fake")

    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._session.add_materials([str(deck)])
    said: list[str] = []
    pet._session.mark_prepared(str(deck), PrepNote(
        folder=str(folder), title="6.3 分数", main_file=str(deck),
        page_count=3, supplement_count=0, pages={1: "导入"}))
    pet._voice = _VoiceForgetSpy()
    pet._say = lambda text: said.append(text)      # type: ignore[method-assign]
    pet._face = ""
    pet._face_until = 0.0
    pet._state = "idle"
    pet._quit_armed = 0.0
    pet._bar = None
    pet._file = None
    pet._showing = False
    return pet, deck, said


def test_forget_command_leaves_the_lesson_empty(tmp_path) -> None:
    """备课中途投错课件——这条命令最主要的用法。

    按下去之后：这一课不再认那份课件、这份笔记没了、已挂的课件卸掉、
    老师还能听到一句"重新拖给我"。课件没开着就别自作主张重读。
    """
    pet, deck, said = _pet_for_forget(tmp_path)

    pet._handle({"type": "command", "name": "forget"})

    assert pet._sess().path is None, "清完还认着那份课件，等于没重来"
    assert pet._voice.detached == 1, "已挂的课件要卸掉，否则问的还是旧内容"
    assert pet._sess().note_for(str(deck)) is None, "笔记还留着，它照样照旧的答"
    assert deck.exists(), "课件是老师的东西，`/重来` 一个字节都不许动"
    assert not pet._voice.attached, "屏幕上一份课件都没开，没有可重读的对象"
    assert said and "忘了" in said[0], "得给一句回执，别让老师猜它清没清"


def test_forget_command_rereads_the_deck_that_is_still_on_screen(tmp_path) -> None:
    """PPT 还放着时 `/重来`：忘的是笔记，不是屏幕上那份。

    以前清完只卸不挂，条上退回"还没加课件"——PPT 明明还在放，老师却得
    自己再拖一遍；而且那一帧不会再报"文件换了"，它永远挂不回来。
    """
    pet, deck, said = _pet_for_forget(tmp_path)
    pet._file = str(deck)
    pet._showing = True

    pet._handle({"type": "command", "name": "forget"})

    assert pet._sess().note_for(str(deck)) is None, "旧笔记要忘掉"
    assert pet._sess().path == str(deck), "屏幕上那份仍是这一课的课本"
    assert pet._voice.detached == 0, "屏幕这份别先卸掉，旧问答留到新的建好"
    assert pet._voice.invalidated == 1, "重读前先让版本键失效"
    assert pet._voice.attached == [str(deck)], "版本失效后走同一条挂载"
    assert said and "重" in said[0], "告诉老师正在重读，别让它看着像没反应"


# ---------- 横条：字从哪儿来、话往哪儿去 ----------


class _VoiceForBar:
    def __init__(self) -> None:
        self.pressed = 0
        self.released: list[int | None] = []
        self.lesson = None

    def press(self) -> None:
        self.pressed += 1

    def release(self, page: int | None) -> None:
        self.released.append(page)


def _pet_with_bar() -> tuple[PetWindow, ChatBar]:
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._bar = ChatBar()
    pet._session = Session()
    pet._notice = ""
    pet._page = 3
    pet._file = None
    pet._pending_file = None
    pet._showing = True
    pet._state = "idle"
    pet._face = ""
    pet._face_until = 0.0
    pet._settings = SimpleNamespace(mock=False)
    pet._open_now = ()
    return pet, pet._bar


def test_bar_gets_the_page_line_that_used_to_live_on_the_body() -> None:
    """状态文字搬家：从"画在小人身上"改成"交给脚下那条"。"""
    pet, bar = _pet_with_bar()
    pet._paint_status()
    assert bar._line(1e9) == ("第 3 页", "dim")


def test_a_notice_takes_over_the_whole_line_for_four_seconds() -> None:
    import time

    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._show_notice("已备好：分数")
    assert bar._line(time.monotonic() + 1.0)[0] == "已备好：分数"
    assert bar._line(time.monotonic() + 4.5)[0] == "第 3 页"


def test_a_book_list_notice_can_be_held_longer() -> None:
    """参考书目要在条上多待一会儿：4 秒不够老师看清是哪几本。"""
    import time

    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._show_notice("参考书就位：教材、教案", seconds=12.0, limit=60)
    assert bar._line(time.monotonic() + 8.0)[0] == "参考书就位：教材、教案"
    assert bar._line(time.monotonic() + 12.5)[0] == "第 3 页"


def test_a_voice_notice_can_bring_its_own_duration_and_room() -> None:
    """语音层知道"这条是书目"，时长和字数上限都跟着事件走，桌宠不另写死一份。"""
    import time

    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._handle({
        "type": "notice",
        "message": "参考书就位：教材、教案、单元测试卷",
        "seconds": 12,
        "limit": 60,
    })
    assert bar._line(time.monotonic() + 8.0)[0] == "参考书就位：教材、教案、单元测试卷"


def test_question_does_not_hijack_the_status_line() -> None:
    """问句以前会盖住那行字 4 秒——一盖就把刚要出的字幕压没了。"""
    pet, bar = _pet_with_bar()
    pet._paint_status()

    pet._handle({"type": "question", "text": "分母表示什么？"})
    assert bar._line(1e9)[0] == "第 3 页", "问句不该占用那一行"

    pet._handle({"type": "answer", "text": "表示平均分成的份数。"})
    assert bar._line(1e9)[0] == "第 3 页"


def test_spoken_sentences_become_the_subtitle() -> None:
    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._handle({"type": "sentence", "text": "分母是平均分成的份数。"})
    pet._handle({"type": "state", "state": "speaking"})

    assert bar._line(__import__("time").monotonic())[0] == "分母是平均分成的份数。"


def test_an_answer_nobody_heard_is_left_on_the_bar() -> None:
    """没配语音 / 合成挂了：整轮没出声，回答的字也得留在条上——不然老师一个字都看不到。

    语音层照常发 sentence 和 answer，只是永远没有 audio_start；条上的字幕以前只跟着
    「正在说」走。本用例必须能红。
    """
    import time

    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._handle({"type": "state", "state": "thinking"})
    pet._handle({"type": "turn_start"})
    pet._handle({"type": "sentence", "text": "分母是平均分成的份数。"})
    pet._handle({"type": "answer", "text": "分母是平均分成的份数。"})
    pet._handle({"type": "state", "state": "idle"})

    assert bar._line(time.monotonic())[0] == "分母是平均分成的份数。"


def test_words_spoken_before_a_silent_failure_are_not_lost() -> None:
    """模型中途报错、这一轮又没出过声：已经吐出来的字是老师唯一看得到的，别跟着报错一起消失。"""
    import time

    pet, bar = _pet_with_bar()
    pet._paint_status()
    pet._handle({"type": "state", "state": "thinking"})
    pet._handle({"type": "turn_start"})
    pet._handle({"type": "sentence", "text": "分母是平均分成的份数。"})
    pet._handle({"type": "error", "message": "这轮没答上来：网络断了，连不上服务。"})
    pet._handle({"type": "state", "state": "idle"})      # 没声音在播，语音层随即归位

    assert bar._line(time.monotonic() + 5.0)[0] == "分母是平均分成的份数。"


def test_pressing_the_bar_mic_listens_without_opening_the_input() -> None:
    """按住说话只变金圈，输入条一动不动——这条是这一版的硬要求。"""
    pet, bar = _pet_with_bar()
    pet._voice = _VoiceForBar()

    pet._press()
    assert pet._voice.pressed == 1
    assert bar._recording is True
    assert bar.open is False

    pet._release()
    assert pet._voice.released == [3]
    assert bar._recording is False


def test_the_bar_also_takes_files_dropped_on_it(monkeypatch) -> None:
    """条压在角色脚底正下方；OLE 只认"真有 alpha 的那块窗口"。

    只给小人挂投放的话，拖到条上那一块就掉到背后的窗口去了——"离小人 100px 内
    松手必须接住"这条硬要求会漏掉正中间最顺手的位置。
    """

    class _FakeBar:
        hwnd = 4242

        def attach(self, _x: int, _y: int) -> None:
            pass

        def set_tags(self, _row) -> None:
            pass

        def tick(self, _now: float) -> None:
            pass

    import digital_human.pet as pet_module

    seen: list[int] = []
    monkeypatch.setattr(pet_module, "ChatBar", _FakeBar)
    monkeypatch.setattr(
        pet_module.dropbox,
        "attach",
        lambda hwnd, _state, _files: (seen.append(hwnd), (object(), True))[1],
    )

    pet = object.__new__(PetWindow)
    pet._lay = SimpleNamespace(avatar=(300, 340))
    pet._open_bar(0, 0)

    assert seen == [4242], "条窗口也要挂上同一套投放回调"


# ---------- 2026-10-30：说话中插播抬手已撤掉 ----------
# 整图没有"抬起"的中间帧，手是瞬移上去的；「请一位同学」那张手势图（原 `beckon` 槽，
# 2026-11-05 随点名一起撤）的语义本来就是叫人，拿来给说话打拍子更是错位
# （用户 2026-10-30 定：抬手只跟语义走）。
# 所以这里不再有按节奏插播的测试；语义时机仍走 _flash → override，见下面那条。


def test_flash_during_speaking_goes_through_the_override() -> None:
    """说话中临时换脸不能被吞：走覆盖态，这是说话中换脸唯一的入口。"""
    calls: list[tuple] = []
    pet = object.__new__(PetWindow)
    pet._face = ""
    pet._face_until = 0.0
    pet._state = "speaking"
    pet._available = lambda: {"nod": ("x",)}
    pet._avatar = SimpleNamespace(override=lambda name, now, hold: calls.append(name))
    pet._flash("nod", hold=2.0)
    assert calls == ["nod"]
    assert pet._face == ""          # 说话中不能走 _face 那条路，它不生效

def _flash_pet(state: str):
    """只会"临时换脸"的桌宠：记录 override 的时长和 _face 的到期时间。"""
    calls: list[tuple] = []
    pet = object.__new__(PetWindow)
    pet._state = state
    pet._pack = SimpleNamespace(states={"nod": (object(),)})
    pet._avatar = SimpleNamespace(
        override=lambda name, now, hold: calls.append((name, hold)),
    )
    return pet, calls


def test_flash_during_speech_caps_the_freeze() -> None:
    """说话中换整图会把嘴冻住：3.5 秒的手势必须封顶到 1.2 秒。"""
    pet, calls = _flash_pet("speaking")
    pet._flash("nod", hold=3.5)
    assert calls == [("nod", OVERRIDE_HOLD_MAX_S)]


def test_flash_while_idle_keeps_the_full_hold() -> None:
    """待机里静态摆 3.5 秒没问题，别跟着一起砍。"""
    pet, calls = _flash_pet("idle")
    pet._flash("nod", hold=3.5)
    assert calls == []
    assert pet._face == "nod"
    assert pet._face_until > time.monotonic() + 3.0


def test_level_event_without_rms_leaves_rms_unknown() -> None:
    """老事件只带 value 不带 rms：要记成"没有信号"，不能记成 0（0 = 静音会把嘴锁死）。"""
    pet = object.__new__(PetWindow)
    pet._level, pet._rms, pet._level_at, pet._has_level = 0.0, None, 0.0, False
    pet._handle({"type": "level", "value": 0.4})
    assert pet._level == 0.4 and pet._rms is None

    pet._handle({"type": "level", "value": 0.4, "rms": 0.07})
    assert pet._rms == 0.07


def test_no_batch_clear_entry_point_left() -> None:
    """`/清空` 和框里那颗「清空」按钮整条拔掉：桌上文件只能一份一份移走。

    留任何一条批量扫光的口，都会绕过 D35——批量清完不去重算上下文，
    下一问还拿着已经删掉的文件答题。反向验证：把 `_clear_materials` /
    `PrepPanel.clear` / `keep_only` 任一件接回去，这条立刻红。
    """
    from digital_human import commands
    from digital_human.prep_ui import PrepPanel

    assert not hasattr(PetWindow, "_clear_materials")
    assert not hasattr(PrepPanel, "clear")
    assert not hasattr(PrepPanel, "keep_only")
    assert commands.parse("/清空", typed=True) == commands.UNKNOWN


def test_switch_deck_while_presenting_is_refused(tmp_path) -> None:
    """放映锁只有一条：右键「改用」也不能动屏幕那份。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    pet._showing = True
    pet._sess().watch(str(tmp_path / "7.2.pptx"), True)

    pet._switch_deck(str(tmp_path / "7.3.pptx"))

    assert pathlib.Path(str(pet._current_deck())).name == "7.2.pptx"
    assert any("放映中" in text for text in pet._notices)


# ---------- 语音条上方那一行标签：点它换课本、点错号删掉 ----------


def _pet_with_lesson(tmp_path, deck: str | None = None):
    """半构造一只桌宠：只带标签条要用的那几个字段。

    课本要从 `session` 读（`_current_deck` 只认它），所以直接钉一节会话，
    不去伪造 `_file`——那会变成"两处都在记课本"，正是这次要收掉的东西。
    """
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._session.pin(deck)
    pet._file = deck
    pet._bar = None
    pet._prep_panel = None
    pet._voice = None
    pet._state = "idle"
    pet._showing = False
    pet._reprep_wait = None
    pet._notices = []
    pet._intake_seq = 0
    pet._intake_done = 0
    pet._intake_held = {}
    pet._show_notice = lambda message, limit=30: pet._notices.append(message)  # type: ignore[method-assign]
    return pet


def _desk_in(pet, tmp_path, names: list[str]) -> list:
    """把这几份摆到桌上：清单只活在 `session` 里，软件自己不落盘（D13/D20）。"""
    files = []
    for name in names:
        path = tmp_path / name
        path.write_text("内容", encoding="utf-8")
        files.append(path)
    pet._sess().add_materials(str(path) for path in files)
    return files


def test_the_row_shows_this_lessons_files_with_the_deck_highlighted(tmp_path) -> None:
    from digital_human import tags

    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    seen: list = []
    pet._bar = SimpleNamespace(set_tags=seen.append, tick=lambda _now: None)

    _desk_in(pet, tmp_path, ["教案.md", "书.pdf", "7.2.pptx"])
    pet._refresh_tags()

    row = seen[-1]
    assert isinstance(row, tags.TagRow)
    assert row.tags[0].full == "7.2.pptx"
    assert row.tags[0].is_deck is True


def test_the_bar_gets_the_full_answer_and_the_spoken_prefix() -> None:
    """完整答案交给条，同时告诉它念到第几个字：没念完的部分留在同一条上。"""
    pet = object.__new__(PetWindow)
    seen: list[tuple[str, int]] = []

    class _Bar:
        def feed_sentence(self, _text: str) -> None:
            pass

        def set_answer(self, full: str, spoken: int) -> None:
            seen.append((full, spoken))

    pet._bar = _Bar()
    pet._answer_spoken = ""
    pet._handle({"type": "turn_start"})
    pet._handle({"type": "sentence", "text": "字" * 600})
    pet._handle({"type": "answer", "text": "字" * 1600})

    assert seen == [("字" * 1600, "字" * 600)]


def test_closing_the_window_keeps_the_desk_and_its_current(tmp_path) -> None:
    """打开 PPT 后再关掉窗口：桌上的清单和"当前"都不动——关窗口不等于收桌子。"""
    deck = str(tmp_path / "7.2.pptx")
    pet = _pet_with_lesson(tmp_path, deck=deck)
    _desk_in(pet, tmp_path, ["教案.md", "7.2.pptx"])
    seen: list = []
    pet._bar = SimpleNamespace(set_tags=seen.append, tick=lambda _now: None)
    pet._sess().watch(deck, True)
    pet._sess().watch(None, False)             # 老师关掉了 PPT

    pet._refresh_tags()

    row = seen[-1]
    assert any(tag.full == "7.2.pptx" and tag.is_deck for tag in row.tags)
    assert any(tag.full == "教案.md" for tag in row.tags)
    assert [pathlib.Path(item).name for item in pet._sess().materials] == ["教案.md", "7.2.pptx"]


def test_clicking_a_tag_switches_the_deck(tmp_path) -> None:
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    switched: list[tuple] = []
    pet._switch_deck = lambda path, files=None: switched.append((path, files))  # type: ignore[method-assign]
    pet._refresh_tags = lambda: None          # type: ignore[method-assign]

    pet._tag_clicked(str(tmp_path / "教案.md"))

    assert [path for path, _files in switched] == [str(tmp_path / "教案.md")]


def test_clicking_a_tag_while_projecting_never_changes_the_screen(tmp_path) -> None:
    """放映锁优先：屏幕那份说了算，点标签只给一句解释。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    switched: list[str] = []
    pet._switch_deck = switched.append        # type: ignore[method-assign]
    pet._showing = True
    pet._sess().watch(str(tmp_path / "7.2.pptx"), True)

    pet._tag_clicked(str(tmp_path / "教案.md"))

    assert switched == []
    assert any("放映中" in text for text in pet._notices)


def test_clicking_the_deck_itself_says_it_is_already_the_deck(tmp_path) -> None:
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    switched: list[str] = []
    pet._switch_deck = switched.append        # type: ignore[method-assign]

    pet._tag_clicked(str(tmp_path / "7.2.pptx"))

    assert switched == []
    assert any("当前这份" in text for text in pet._notices)


def test_removing_a_tag_takes_the_file_out_of_the_one_list(tmp_path) -> None:
    """只有一张账：标签删了，`session` 的清单里也没了，框才不会把它写回去。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    files = _desk_in(pet, tmp_path, ["教案.md", "书.pdf", "7.2.pptx"])
    prepared: list[tuple] = []
    pet._voice = SimpleNamespace(
        reuses=lambda path: False,
        prepare=lambda path, files=None, **kw: prepared.append((path, files))
    )
    pet._refresh_tags = lambda: None          # type: ignore[method-assign]

    pet._tag_removed(str(files[0]))

    kept = [pathlib.Path(item).name for item in pet._sess().materials]
    assert "教案.md" not in kept
    assert "书.pdf" in kept
    assert prepared and prepared[0][0].endswith("7.2.pptx")
    assert any("已移除" in text for text in pet._notices)


def test_removing_a_tag_while_speaking_waits_for_the_sentence(tmp_path) -> None:
    """不掐断半句话：正在说就记下，等这一轮答完再重算。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    files = _desk_in(pet, tmp_path, ["教案.md", "7.2.pptx"])
    prepared: list[tuple] = []
    pet._voice = SimpleNamespace(
        reuses=lambda path: False,
        prepare=lambda path, files=None, **kw: prepared.append((path, files))
    )
    pet._refresh_tags = lambda: None          # type: ignore[method-assign]
    pet._state = "speaking"

    pet._tag_removed(str(files[0]))

    assert prepared == []
    assert pet._reprep_wait is not None

    pet._state = "idle"
    job, pet._reprep_wait = pet._reprep_wait, None
    pet._reprepare(job)
    assert prepared and prepared[0][0].endswith("7.2.pptx")


def test_dropping_files_goes_on_the_desk_right_away(tmp_path) -> None:
    """拖进来当场就进清单：标签条不用等备课跑完才看得见，也不用谁再点一下"提交"。"""
    from digital_human.prep_ui import PrepPanel

    pet = _pet_with_lesson(tmp_path)
    import queue as _q
    pet._queue = _q.Queue()
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    note = tmp_path / "教案.md"
    note.write_text("内容", encoding="utf-8")

    panel = PrepPanel(1.0, session=pet._sess())
    panel._measure()
    pet._open_prep_panel = lambda ask=None: panel   # type: ignore[method-assign]
    pet._refresh_tags = lambda: None                    # type: ignore[method-assign]
    pet._bounce_until = 0.0

    _drop_now(pet, [str(deck), str(note)])

    got = [pathlib.Path(item).name for item in pet._sess().materials]
    assert got == ["7.2.pptx", "教案.md"]
    assert [row.name for row in panel._rows] == got     # 框和标签条读同一份账


def test_prep_round_ended_with_panel_closed_picks_up_files_added_since(tmp_path) -> None:
    """备课跑着时关了框、又拖进来几份：框没了，桌宠兜底接着读（D1）。

    排队的活儿在备课框手里，框一关 finish 就没人调——这儿必须有人接住，
    不然「读完就接着读」是一句空话。
    """
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    session = Session()
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    late = tmp_path / "参考书.md"
    late.write_text("# 参考书\n", encoding="utf-8")
    session.watch(str(deck))
    session.add_materials([str(deck), str(late)])
    pet._session = session
    pet._prep_panel = None
    pet._prep_files = [str(deck)]          # 这一轮只备过 deck
    pet._prep_waiting = None
    pet._show_notice = lambda text, **_kw: None

    ran: list[tuple[str, tuple]] = []

    class _Voice:
        def prepare(self, main: str, files=None, *, no_deck: bool = False) -> None:
            ran.append((main, tuple(files or ())))

    pet._voice = _Voice()
    pet._reprep_desk_grown()

    assert pet._prep_waiting is None
    assert ran, "多出来的文件没有接着读"
    assert [pathlib.Path(item).name for item in ran[0][1]] == ["7.2.pptx", "参考书.md"]

    # 这一轮把桌面全备过了：再对一遍账，不许凭空再跑一轮
    pet._prep_files = list(ran[0][1])
    pet._reprep_desk_grown()
    assert len(ran) == 1


def test_prep_ok_event_wires_the_desk_grown_reprep(tmp_path) -> None:
    """备课 ok 事件必须接到兜底：`_handle` 里那行接线拆掉，这条就得红（D1）。

    只锁方法不锁接线是两把锁缺一把（项目记忆教训一）：接线断了，
    方法再对也永远不会有人调。
    """
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    session = Session()
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    late = tmp_path / "参考书.md"
    late.write_text("# 参考书\n", encoding="utf-8")
    session.watch(str(deck))
    session.add_materials([str(deck), str(late)])
    pet._session = session
    pet._prep_panel = None
    pet._prep_files = [str(deck)]          # 这一轮只备过 deck
    pet._prep_waiting = None
    pet._show_notice = lambda text, **_kw: None

    ran: list[tuple[str, tuple]] = []

    class _Voice:
        def prepare(self, main: str, files=None, *, no_deck: bool = False) -> None:
            ran.append((main, tuple(files or ())))

    pet._voice = _Voice()
    pet._handle({
        "type": "prep", "ok": True, "cancelled": False,
        "message": "已备好", "main": str(deck), "folder": str(tmp_path), "note": None,
    })

    assert ran, "接线断了：备课 ok 之后没人接着读多出来的文件"
    assert [pathlib.Path(item).name for item in ran[0][1]] == ["7.2.pptx", "参考书.md"]


def test_a_batch_dropped_while_reading_waits_for_the_round_to_end(tmp_path) -> None:
    """上一轮还在读：`_apply_prep` 不许再插一轮，也不许把 `_prep_files` 换掉（D1）。

    voice 那边会直接扔活；更糟的是账一换，兜底就对不上账，新拖进来的
    那份永远读不到——老师真实路径上就是这么丢的。
    """
    from digital_human.prep_ui import Job
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    session = Session()
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    late = tmp_path / "参考书.md"
    late.write_text("# 参考书\n", encoding="utf-8")
    session.watch(str(deck))
    session.add_materials([str(deck), str(late)])
    pet._session = session
    pet._prep_panel = None
    pet._prep_files = [str(deck)]          # 这一轮只备过 deck
    pet._prep_waiting = None
    notices: list[str] = []
    pet._show_notice = lambda text, **_kw: notices.append(text)

    ran: list[tuple[str, tuple]] = []

    class _BusyVoice:
        preparing = True

        def prepare(self, main: str, files=None, *, no_deck: bool = False) -> None:
            ran.append((main, tuple(files or ())))

    pet._voice = _BusyVoice()
    pet._apply_prep(Job("prep", str(tmp_path), (str(deck), str(late)), str(deck)))

    assert ran == []                       # 不插队：插进去 voice 只会扔活
    assert pet._prep_files == [str(deck)]  # 账没被提前换掉
    assert notices and "接着读" in notices[0]

    # 上一轮读完：兜底拿清单对账，多出来的接着读
    pet._voice.preparing = False
    pet._reprep_desk_grown()
    assert [pathlib.Path(item).name for item in ran[0][1]] == ["7.2.pptx", "参考书.md"]


# ---------- 备课还在跑时删资料：备完按桌上现况重备（审查问题 13） ----------


class _PrepVoice:
    """只记「叫它备了哪几份」的 voice。`preparing` 由用例拨动，模拟上一轮还在读。"""

    def __init__(self) -> None:
        self.preparing = False
        self.rounds: list[tuple[str, tuple[str, ...]]] = []

    def prepare(self, main: str, files=None, *, no_deck: bool = False) -> None:
        if self.preparing:                  # 真的 voice 在这时只回一句提示、不接活
            return
        self.rounds.append((main, tuple(files or ())))

    def detach_lesson(self) -> None:
        pass


def _prep_done(deck: str, folder: str, note=None) -> dict:
    """voice 报来的「这一轮备好了」。"""
    event = {"type": "prep", "ok": True, "cancelled": False,
             "message": "已备好", "main": deck, "folder": folder}
    if note is not None:
        event["note"] = note
    return event


def _pet_reading(tmp_path, names: list[str], deck: str = "7.2.pptx"):
    """一只「这一轮正在读」的桌宠：`deck` + `names` 都在桌上，这一轮读的就是它们。"""
    from digital_human.prep_ui import Job
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._prep_panel = None
    pet._prep_waiting = None
    pet._reprep_wait = None
    pet._state = "idle"
    pet._showing = False
    pet._file = None
    pet._prep_files = None
    pet._prep_desk = None
    pet._show_notice = lambda text, **_kw: None
    pet._refresh_tags = lambda: None  # type: ignore[method-assign]
    files = _desk_in(pet, tmp_path, [deck, *names])
    pet._sess().watch(str(files[0]))
    pet._voice = _PrepVoice()
    job = Job("prep", str(tmp_path), tuple(str(item) for item in files), str(files[0]))
    pet._apply_prep(job)
    return pet, [str(item) for item in files]


def test_removing_a_tag_while_reading_is_re_read_when_the_round_ends(tmp_path) -> None:
    """真实顺序锁一遍：开读 → 还在读时在标签上点 × → 手头这轮备完 → 按剩下的资料再备一轮。

    删的那一刻重备会被 voice 扔掉（它只认一轮）；备完之后兜底又只对「多了谁」、
    不对「少了谁」——被删的那份就整节课留在它手里，标签上却早没了。
    只锁方法不锁接线是两把锁缺一把：`_handle` 里那行对账拆掉，这条就得红。
    """
    pet, (deck, gone, kept) = _pet_reading(tmp_path, ["不要了.md", "参考书.md"])
    pet._voice.preparing = True             # 还在读……
    pet._tag_removed(gone)                  # ……老师在标签上点 ×
    assert pet._voice.rounds == [(deck, (deck, gone, kept))], "备课还在跑，不许插队"

    pet._voice.preparing = False            # 手头这轮备完（它的结果里还有被删的那份）
    pet._handle(_prep_done(deck, str(tmp_path)))

    assert pet._voice.rounds[-1] == (deck, (deck, kept)), "被删的那份没按桌上现况重备"

    # 重备的这一轮也备完了：账已经对上桌面，不许凭空再跑一轮
    pet._handle(_prep_done(deck, str(tmp_path)))
    assert len(pet._voice.rounds) == 2


def test_a_round_that_read_a_deleted_file_is_not_applied(tmp_path) -> None:
    """读的还是删之前清单的那一轮：结果不作数，等按现况重备的那一轮。

    认了它，就是一边说「已移除」，一边把带着那份的笔记和课件挂上去。
    """
    from digital_human.prep import PrepNote

    pet, (deck, gone, _kept) = _pet_reading(tmp_path, ["不要了.md", "参考书.md"])
    session = pet._sess()
    attached: list[str] = []
    pet._load_current = lambda path: attached.append(path)  # type: ignore[method-assign]
    pet._flash = lambda *names, **kw: None  # type: ignore[method-assign]
    pet._beep = lambda *names, **kw: None  # type: ignore[method-assign]
    pet._voice.preparing = True
    pet._tag_removed(gone)
    pet._voice.preparing = False
    stale = PrepNote(folder=str(tmp_path), title="旧的这一轮", main_file=deck,
                     page_count=1, supplement_count=1, pages={1: "还带着被删的那份"})

    pet._handle(_prep_done(deck, str(tmp_path), stale))
    pet._handle({"type": "prepared", "main": deck, "folder": str(tmp_path)})

    assert session.note_for(deck) is None, "读的是删之前的清单，这份笔记不作数"
    assert attached == [], "带着被删文件的那一摊不许挂上去"

    # 按现况重备的那一轮读完了：它的结果才算数
    fresh = PrepNote(folder=str(tmp_path), title="新的这一轮", main_file=deck,
                     page_count=1, supplement_count=1, pages={1: "桌上只剩课件"})
    pet._handle(_prep_done(deck, str(tmp_path), fresh))
    pet._handle({"type": "prepared", "main": deck, "folder": str(tmp_path)})
    assert session.note_for(deck) is fresh
    assert attached == [deck]


def test_removing_everything_while_reading_does_not_bring_it_back(tmp_path) -> None:
    """备课还在跑时把资料删光：这一轮备完也不许把删掉的那一摊装回来。

    老师删光就是「这摊不要了」（D32/D35）。旧实现照常收下这一轮的笔记、照常挂载——
    删了等于白删。
    """
    from digital_human.prep import PrepNote

    pet, (deck, plan) = _pet_reading(tmp_path, ["教案.md"])
    session = pet._sess()
    attached: list[str] = []
    pet._load_current = lambda path: attached.append(path)  # type: ignore[method-assign]
    pet._voice.preparing = True
    pet._tag_removed(plan)
    pet._tag_removed(deck)
    pet._voice.preparing = False
    stale = PrepNote(folder=str(tmp_path), title="删光之前的那一摊", main_file=deck,
                     page_count=1, supplement_count=1, pages={1: "整摊都删了"})

    pet._handle(_prep_done(deck, str(tmp_path), stale))
    pet._handle({"type": "prepared", "main": deck, "folder": str(tmp_path)})

    assert session.materials == ()
    assert session.note_for(deck) is None, "删光了，这一轮的笔记还记了回去"
    assert attached == [], "删掉的那一摊又被挂了回去"
    assert pet._voice.rounds == [(deck, (deck, plan))], "一份不剩，没什么可备的"


def test_a_deck_that_was_never_on_the_desk_is_not_a_removal(tmp_path) -> None:
    """当前课件是老师直接用 PowerPoint 打开的（从没拖进来）：它不在桌上不算「被删了」。

    拿读过的清单逐个去对桌面，会把它当成少了一份：备完一轮又一轮，永远停不下来。
    """
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    session = Session()
    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    book = tmp_path / "参考书.md"
    book.write_text("# 参考书\n", encoding="utf-8")
    session.watch(str(deck))                # 老师用 PowerPoint 直接打开的，没拖进来
    session.add_materials([str(book)])
    pet._session = session
    pet._prep_panel = None
    pet._prep_waiting = None
    pet._show_notice = lambda text, **_kw: None
    pet._voice = _PrepVoice()
    pet._prep_files = [str(deck), str(book)]     # 备课顺带读了当前课件……
    pet._prep_desk = (str(book),)                # ……开读那一刻桌上只有参考书

    pet._handle(_prep_done(str(deck), str(tmp_path)))

    assert pet._voice.rounds == []


def test_removing_a_tag_between_rounds_re_preps_exactly_once(tmp_path) -> None:
    """平时删一份（没有备课在跑）：重备一轮就够，备完不许再补一轮白读一遍。

    守的是「只加对账、不记账」的半截修法：重备那一轮不记账，备完兜底拿上一轮的
    清单来对，就会发现「少了一份」，于是整摊再读一遍。
    """
    pet, (deck, gone, kept) = _pet_reading(tmp_path, ["不要了.md", "参考书.md"])
    pet._handle(_prep_done(deck, str(tmp_path)))     # 手头这轮备完了

    pet._tag_removed(gone)

    assert pet._voice.rounds[-1] == (deck, (deck, kept))
    # 重备这一轮开读时的桌面快照也得跟着换：不然备完拿旧清单一对，又会多跑一轮
    assert pet._prep_desk == tuple(pet._sess().materials) == (deck, kept)
    pet._handle(_prep_done(deck, str(tmp_path)))
    assert len(pet._voice.rounds) == 2


def test_the_prep_box_drops_the_row_the_tag_bar_already_removed(tmp_path) -> None:
    """标签条那边先动了账，框里那一行也得跟着走——不然老师看到的就是「删了又回来」。"""
    from digital_human.prep_ui import PrepPanel

    pet = _pet_with_lesson(tmp_path)
    _deck_path, book = _desk_in(pet, tmp_path, ["7.2.pptx", "参考书.md"])
    panel = PrepPanel(1.0, session=pet._sess())
    panel._measure()

    pet._tag_removed(str(book))            # 标签条先删：账是它动的
    panel.drop(str(book))                  # 框随后跟着删——账里已经没它了

    assert [row.name for row in panel._rows] == ["7.2.pptx"]


def test_a_failed_round_with_no_box_stays_readable_long_enough() -> None:
    """框已经关了：失败/取消只剩桌宠那条卡片，8 秒、60 字（不再四秒一闪就没了）。"""
    pet = object.__new__(PetWindow)
    pet._prep_panel = None
    pet._prep_files = None
    notices: list[tuple[str, dict]] = []
    pet._show_notice = lambda text, **kw: notices.append((text, kw))

    pet._handle({
        "type": "prep", "ok": False, "cancelled": True,
        "message": "备课已取消，清单还在，动了清单就重新读",
    })

    assert len(notices) == 1
    text, kw = notices[0]
    assert "取消" in text
    assert kw.get("seconds") == 8
    assert kw.get("limit") == 60


def test_a_failed_round_rewrites_the_queued_box_note() -> None:
    """框正被 hold 挡着（等下一轮）：这一轮失败的结果得把「读完接着读」那句假话改掉。"""

    class _HeldPanel:
        alive = True

        def __init__(self) -> None:
            self.said = ""

        def finish(self, ok: bool, message: str, cancelled: bool = False) -> bool:
            return False               # 框认的是自己那一轮，别人的结果不收

        def say(self, text: str) -> None:
            self.said = text

    pet = object.__new__(PetWindow)
    panel = _HeldPanel()
    pet._prep_panel = panel
    pet._prep_files = None
    notices: list[str] = []
    pet._show_notice = lambda text, **_kw: notices.append(text)

    pet._handle({
        "type": "prep", "ok": False, "cancelled": False,
        "message": "备课失败：整份是扫描件，读不出文字",
    })

    assert panel.said == "备课失败：整份是扫描件，读不出文字"
    assert notices == ["备课失败：整份是扫描件，读不出文字"]


def test_prepared_event_asks_the_voice_to_refresh_the_prompt() -> None:
    """备课完必须让当前问答把最新章地图拼进提示词（D2）。

    docx/md 不会因为笔记更新而重挂，这条接线拆掉，地图就永远进不去当轮 system。
    """
    refreshed: list[int] = []

    class _Voice(_VoiceSpy):
        def refresh_prompt(self) -> None:
            refreshed.append(1)

    pet = object.__new__(PetWindow)
    pet._voice = _Voice()
    pet._showing = False
    pet._file = None
    pet._apply_prepared(r"C:\课\书.md")

    assert pet._voice.calls == [r"C:\课\书.md"]
    assert refreshed == [1]


# ---------- 开机是白纸一张：跨运行记忆整条拔掉（D13） ----------


def test_no_cross_run_lesson_memory_left() -> None:
    """「上次那一课」这套东西必须一处不剩：记、读、接回、来源标记全都没了。

    留着任何一件，重开软件就会自己把上一批文件抬回桌面，正好违背 D13
    「退出即清」和验收剧本第 5 条。反向验证：把 `remember_lesson` /
    `last_lesson` / `forget_lesson` / `Session.restore` / `SOURCE_RESTORE`
    任一件接回去，这条立刻红。
    """
    import digital_human.intake as intake_module
    import digital_human.pet as pet_module
    from digital_human.session import Session

    for gone in ("remember_lesson", "last_lesson", "forget_lesson"):
        assert not hasattr(config, gone), f"config.{gone} 还在"
    assert not hasattr(pet_module.PetWindow, "_restore_last_lesson")
    assert not hasattr(Session, "restore")
    assert not hasattr(intake_module, "SOURCE_RESTORE")


def test_an_old_last_lesson_key_is_dead_weight(tmp_path) -> None:
    """老 settings.json 里残留的 `last_lesson`：没人读它，也不影响开机桌面。"""
    from digital_human.session import Session

    deck = tmp_path / "7.2.pptx"
    deck.write_bytes(b"x")
    config.write_settings(last_lesson=str(deck))
    assert config.read_settings().get("last_lesson") == str(deck)

    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._file = None

    assert pet._current_deck() is None
    assert pet._sess().window_file is None


# ---------- 没有课本：清单跟着第一份拖进来的文件走 ----------


def test_a_material_only_drop_anchors_to_the_lessons_folder(tmp_path) -> None:
    """一节没有课件的课（只拖了 docx 教案）：备课从它自己那个文件夹读起。

    2026-11-01 拍板选 A：资料在哪个文件夹，这一课就从哪儿读，不串到别处。
    现在连账本都不留——软件自己不往老师文件夹里写任何东西（D13/D20）。
    """
    from digital_human import materials

    home = tmp_path / "这一课"
    home.mkdir()
    first = home / "教案.docx"
    first.write_bytes(b"x")
    other = tmp_path / "别处" / "书.pdf"
    other.parent.mkdir()
    other.write_bytes(b"y")

    pet = _pet_with_lesson(tmp_path)
    pet._sess().add_materials([str(first), str(other)])

    assert pet._prep_folder() == str(home)
    assert not (home / materials.NOTE_DIR).exists(), "老师文件夹里不该再写笔记"
    assert [path.name for path in home.iterdir()] == ["教案.docx"]


def test_removing_the_deck_tag_also_clears_the_deck_itself(tmp_path) -> None:
    """删当前课件：标签没了、会话里也没了，重备不许再把它读回来。"""
    deck = tmp_path / "7.2.pptx"
    pet = _pet_with_lesson(tmp_path, deck=str(deck))
    files = _desk_in(pet, tmp_path, ["教案.md", "7.2.pptx"])
    prepared: list[tuple] = []
    pet._voice = SimpleNamespace(
        prepare=lambda path, files=None, **kw: prepared.append((path, files, kw))
    )

    pet._tag_removed(str(files[1]))

    assert pet._current_deck() is None
    assert [pathlib.Path(item).name for item in pet._sess().materials] == ["教案.md"]
    assert prepared and prepared[0][0] == str(tmp_path)
    assert prepared[0][2].get("no_deck") is True
    assert [os.path.basename(item) for item in prepared[0][1]] == ["教案.md"]


def test_removing_the_only_file_stops_the_lesson(tmp_path) -> None:
    """删掉清单里最后一份（正是当前课件）：它得当场闭嘴，不能还拿它答题。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    files = _desk_in(pet, tmp_path, ["7.2.pptx"])
    detached: list[bool] = []
    pet._voice = SimpleNamespace(detach_lesson=lambda: detached.append(True))

    pet._tag_removed(str(files[0]))

    assert pet._current_deck() is None
    assert detached == [True]


def test_removing_the_deck_while_projecting_keeps_the_one_list(tmp_path) -> None:
    """放映中屏幕那份是页码锚点：这一删先不认，清单一个字不动，只说为什么。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    files = _desk_in(pet, tmp_path, ["教案.md", "7.2.pptx"])
    prepared: list[tuple] = []
    pet._voice = SimpleNamespace(prepare=lambda *a, **kw: prepared.append((a, kw)))
    pet._showing = True
    pet._sess().watch(str(tmp_path / "7.2.pptx"), True)

    pet._tag_removed(str(files[1]))

    assert pet._current_deck() == str(tmp_path / "7.2.pptx")
    assert [pathlib.Path(item).name for item in pet._sess().materials] == ["教案.md", "7.2.pptx"]
    assert prepared == []
    assert any("放映中" in text for text in pet._notices)


def test_clicking_a_tag_only_moves_the_focus(tmp_path) -> None:
    """点标签换当前不再重读整批资料：只改焦点，回答接着来。"""
    pet = _pet_with_lesson(tmp_path, deck=str(tmp_path / "7.2.pptx"))
    _desk_in(pet, tmp_path, ["教案.md", "7.2.pptx"])
    focused: list[str] = []
    prepared: list[str] = []
    pet._voice = SimpleNamespace(
        reuses=lambda path: False,
        attach_lesson_file=focused.append,
        prepare=lambda *args, **kwargs: prepared.append("prepare"),
    )

    pet._tag_clicked(str(tmp_path / "教案.md"))

    assert focused and os.path.basename(focused[0]) == "教案.md"
    assert prepared == []                      # 不重备
    assert os.path.basename(pet._current_deck() or "") == "教案.md"


def test_preparing_without_a_deck_reads_from_the_lessons_folder(tmp_path) -> None:
    """只拖了资料就点备课：拿这一课的文件夹当读的起点，明确告诉语音"没有课本"。"""
    from digital_human.prep_ui import Job

    note = tmp_path / "教案.md"
    note.write_text("内容", encoding="utf-8")
    pet = _pet_with_lesson(tmp_path)
    prepared: list[tuple] = []
    pet._voice = SimpleNamespace(
        prepare=lambda path, files=None, **kw: prepared.append((path, files, kw))
    )

    pet._apply_prep(Job("prep", str(tmp_path), (str(note),), ""))

    assert prepared and prepared[0][0] == str(tmp_path)
    assert prepared[0][1] == [str(note)]
    assert prepared[0][2].get("no_deck") is True


def test_a_finished_prep_without_a_deck_keeps_the_folder_note(tmp_path) -> None:
    """备课跑完、没有课本：笔记挂在这个文件夹上，问里面的任何一份都认得回来。"""
    from digital_human.prep import PrepNote

    pet = _pet_with_lesson(tmp_path)
    pet._prep_panel = None
    note = PrepNote(folder=str(tmp_path), title=tmp_path.name, main_file="",
                    page_count=0, supplement_count=1, pages={})

    pet._handle({
        "type": "prep",
        "ok": True,
        "message": "已备好",
        "main": "",
        "folder": str(tmp_path),
        "note": note,
    })

    assert pet._current_deck() is None
    assert pet._sess().note_for(str(tmp_path)) is note


def test_a_finished_prep_without_a_deck_attaches_the_folder() -> None:
    """真备好了：挂文件夹，问哪段就去里面捞；不假装有课本。"""
    pet = _pet_for_prepared(showing=False, file=None)

    pet._apply_prepared("", r"C:\课\这一课")

    assert pet._voice.calls == [r"C:\课\这一课"]
    assert pet._voice.folders == []


# ---------- 同一份文件的多个入口：只许装载一次 ----------


class _ReuseVoice:
    """只回答"这份是不是已经在手"，并把每次装载记下来。"""

    def __init__(self) -> None:
        self.attached: list[str] = []
        self.holds = False

    def reuses(self, path: str) -> bool:
        return self.holds

    def attach_lesson_file(self, path: str) -> None:
        self.attached.append(path)
        self.holds = True              # 第一次装载之后，这份就归它管了


def _pet_for_loading(tmp_path) -> PetWindow:
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._voice = _ReuseVoice()
    pet._session = Session()
    pet._pending_file = None
    pet._file = None
    pet._showing = False
    pet._page = None
    pet._state = "idle"
    pet._paint_status = lambda: None        # type: ignore[method-assign]
    pet._refresh_tags = lambda: None        # type: ignore[method-assign]
    pet._sync_prep_panel = lambda: None     # type: ignore[method-assign]
    return pet


def test_dropping_then_opening_the_same_file_loads_it_once(tmp_path) -> None:
    """拖入 → 等一下 → PowerPoint 打开同一份：两个入口，只装载一次。"""
    deck = str(tmp_path / "7.2.pptx")
    (tmp_path / "7.2.pptx").write_bytes(b"x")
    pet = _pet_for_loading(tmp_path)

    pet._load_current(deck)                 # 拖入
    time.sleep(0.2)
    pet._handle(("file", deck))             # 打开文件事件

    assert pet._voice.attached == [deck]


def test_dropping_then_opening_immediately_loads_it_once(tmp_path) -> None:
    """拖入后立刻打开（无间隔）：还是只装载一次。"""
    deck = str(tmp_path / "7.2.pptx")
    (tmp_path / "7.2.pptx").write_bytes(b"x")
    pet = _pet_for_loading(tmp_path)

    pet._load_current(deck)                 # 拖入
    pet._handle(("file", deck))             # 前后脚打开

    assert pet._voice.attached == [deck]


def test_opening_then_dropping_the_same_file_loads_it_once(tmp_path) -> None:
    """先打开、再拖入同一份：同一条装载路，不另起一次。"""
    deck = str(tmp_path / "7.2.pptx")
    (tmp_path / "7.2.pptx").write_bytes(b"x")
    pet = _pet_for_loading(tmp_path)

    pet._handle(("file", deck))             # 打开
    pet._load_current(deck)                 # 再拖进来

    assert pet._voice.attached == [deck]


class _PoolVoice:
    """已经挂着一摊资料的 voice：记下每次要求重挂。"""

    def __init__(self, sources: list[dict]) -> None:
        self.lesson = SimpleNamespace(sources=sources)
        self.attached: list[str] = []

    def reuses(self, path: str) -> bool:
        return False

    def attach_lesson_file(self, path: str) -> None:
        self.attached.append(path)


def _pool_pet(sources: list[dict], loaded: str, version: tuple[int, int, float]):
    from digital_human.session import Session

    pet = object.__new__(PetWindow)
    pet._voice = _PoolVoice(sources)
    pet._session = Session()
    pet._session.mark_loaded(loaded, version, SimpleNamespace(sources=sources))
    pet._pending_file = None
    return pet


def _note_for(a, b) -> object:
    from digital_human.prep import PrepNote

    return PrepNote(
        folder=str(a.parent), title=a.stem, main_file=str(a), page_count=1,
        supplement_count=1, pages={},
        sources=[
            {"name": a.name, "type": "md", "role": "main", "path": str(a)},
            {"name": b.name, "type": "md", "role": "supplement", "path": str(b)},
        ],
        created=555.0,
    )


def test_a_reprepared_markdown_reloads_with_the_new_batch(tmp_path) -> None:
    """先放 A 再放 B：重备完必须按新笔记重挂，不许停在只有 A 的旧那一摊。

    2026-12-22 真机：B 已读进新笔记，但"同池非跟页文件只换指针"把重挂挡在门外，
    上下文一直是 1226 字的 A，问 B 总答 A。
    """
    a = tmp_path / "A.md"
    a.write_text("# A\n", encoding="utf-8")
    b = tmp_path / "B.md"
    b.write_text("# B\n", encoding="utf-8")
    pet = _pool_pet([{"path": str(a)}], str(a), (1, 1, 0.0))   # 挂的是只有 A 的旧版
    pet._sess().mark_prepared(str(a), _note_for(a, b))          # 重备出了新笔记 created 变了

    pet._load_current(str(a))

    assert pet._voice.attached == [str(a)]


def test_switching_current_within_the_same_pool_still_only_moves_the_pointer(tmp_path) -> None:
    """资料没变、已经按最新笔记读过：同池换当前仍然不重读。"""
    a = tmp_path / "A.md"
    a.write_text("# A\n", encoding="utf-8")
    b = tmp_path / "B.md"
    b.write_text("# B\n", encoding="utf-8")
    sources = [{"path": str(a)}, {"path": str(b)}]
    pet = _pool_pet(sources, str(a), (1, 1, 555.0))
    pet._sess().mark_prepared(str(a), _note_for(a, b))

    pet._load_current(str(b))

    assert pet._voice.attached == []


# ---------- 盯课件那条路：COM 打回来也不许把线程带走 ----------


def test_the_watcher_keeps_polling_after_one_com_error(monkeypatch, tmp_path) -> None:
    """COM 打回来一次只记一笔：盯课件的线程不许因此退出。"""
    import queue as queue_module
    import threading

    from digital_human import show

    pet = object.__new__(PetWindow)
    pet._stop = threading.Event()
    pet._queue = queue_module.Queue()
    pet._open_now = []
    calls: list[int] = []

    def poll():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("call rejected")
        return str(tmp_path / "7.2.pptx"), 1, False

    monkeypatch.setattr(show, "poll", poll)
    monkeypatch.setattr(show, "open_files", list)
    monkeypatch.setattr(show, "reset", lambda: None)

    thread = threading.Thread(target=pet._watch, daemon=True)
    thread.start()
    deadline = time.monotonic() + 3
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    pet._stop.set()
    thread.join(timeout=3)

    assert len(calls) >= 2                  # 出错之后还在问
    assert not thread.is_alive()
    assert pet._queue.get_nowait() == ("file", str(tmp_path / "7.2.pptx"))


def test_the_crash_dump_only_walks_the_faulting_thread(monkeypatch) -> None:
    """全线程 dump 没有 GIL，摸别的线程的帧会把整只桌宠带走。"""
    import faulthandler

    from digital_human import main

    seen: dict = {}
    monkeypatch.setattr(faulthandler, "enable", lambda **kwargs: seen.update(kwargs))
    main._enable_crash_dump()
    try:
        assert seen.get("all_threads") is False
    finally:
        handle = main._CRASH_LOG
        main._CRASH_LOG = None
        if handle is not None:
            handle.close()


def test_opening_the_pet_lands_the_memory_file(tmp_path, monkeypatch) -> None:
    """双击打开就该有 `记忆.md`：说明书教老师去改这个文件，不落下去他就扑空。

    锁的是**调用点**（接线锁）——`ensure_files()` 自己怎么写模板，`test_agent_memory.py` 已经绿过。
    """
    from digital_human import agent_memory
    from digital_human import pet as pet_module

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    monkeypatch.setattr(pet_module, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(
        pet_module, "PetWindow",
        lambda settings: SimpleNamespace(run=lambda: None),
    )
    try:
        pet_module.run_pet(Settings(mock=True))

        assert (agent_memory.agent_dir() / agent_memory.MEMORY_FILE).exists()
    finally:
        config.data_dir.cache_clear()


def test_unknown_command_answers_instead_of_going_silent() -> None:
    """打了不存在的命令（含已经砍掉的 `/点名` `/安静`）：必须回一句能用的是哪几条。

    锁 `_run_command` 的兜底分支：改成静默 `pass`，老师只会以为小人卡住了。
    """
    from digital_human import commands

    pet = object.__new__(PetWindow)
    notes: list[str] = []
    pet._show_notice = lambda text, limit=30: notes.append(text)  # type: ignore[method-assign]

    pet._run_command(commands.UNKNOWN)

    assert notes and "没这个命令" in notes[0], notes
    assert "/重来" in notes[0]
    assert "/清空" not in notes[0], "已砍掉的命令不许再出现在回执里——老师照着打只会再撞一次"


def test_a_missing_key_opens_settings_instead_of_saying_retry(monkeypatch) -> None:
    """没填 Key 时语音起不来：该说「请填 Key」并打开设置窗，「稍后重开」是句假话（审查问题 29）。"""
    from digital_human import pet as pet_module
    from digital_human.providers.base import ProviderError

    pet = object.__new__(PetWindow)
    queue: list = []
    pet._queue = SimpleNamespace(put=queue.append)
    pet._settings = Settings(mock=True)
    pet._voice_gate = lambda: None
    pet._voice_current = lambda: None
    pet._sess = lambda: SimpleNamespace(note_for=lambda path: None)

    def refuse(*args, **kwargs):
        raise ProviderError("阿里云还没填 Key：先在设置里填上再开课", kind="auth")

    monkeypatch.setattr(pet_module, "PetVoice", refuse)
    pet._boot()

    assert queue and queue[0].get("type") == "settings_needed"
    assert "填 Key" in queue[0]["message"]


def test_a_shaky_boot_still_says_retry(monkeypatch) -> None:
    """网络抖动那种还是「稍后重开」——别把所有失败都推去开设置窗。"""
    from digital_human import pet as pet_module
    from digital_human.providers.base import ProviderError

    pet = object.__new__(PetWindow)
    queue: list = []
    pet._queue = SimpleNamespace(put=queue.append)
    pet._settings = Settings(mock=True)
    pet._voice_gate = lambda: None
    pet._voice_current = lambda: None
    pet._sess = lambda: SimpleNamespace(note_for=lambda path: None)

    def refuse(*args, **kwargs):
        raise ProviderError("连不上", kind="network")

    monkeypatch.setattr(pet_module, "PetVoice", refuse)
    pet._boot()

    assert queue and queue[0].get("type") == "notice"


def test_dropping_a_huge_folder_does_not_freeze_the_ui_thread(monkeypatch) -> None:
    """扫描挪到后台：界面线程当场说「✓ 收下了」就返回，不等 3400 个文件扫完（审查问题 20）。"""
    import digital_human.intake as intake_module
    import digital_human.pet as pet_module

    monkeypatch.setattr(pet_module, "log", lambda _message: None)
    release = threading.Event()

    def slow_decide(paths, current=None):
        release.wait(5.0)                  # 模拟慢扫描：直到测试放行
        return SimpleNamespace(files=(), rejects=("x",), main=None, docs=(), notes=())

    monkeypatch.setattr(intake_module, "decide", slow_decide)
    pet = _pet_for_drops()
    notices: list[str] = []
    pet._show_notice = lambda message, **_kw: notices.append(str(message))  # type: ignore[method-assign]

    started = time.monotonic()
    pet._intake([r"C:\不存在的目录"])
    assert time.monotonic() - started < 0.5, "界面线程被扫描挡住了"
    # 扫完之前只能应一声「收到了」，不能先说「✓ 收下了」——扫完才知道有没有能用的
    assert notices == ["收到，正在看…"]
    release.set()


def test_restarting_the_voice_carries_the_conversation_and_resets_the_face() -> None:
    """改设置重启语音：对话记录带过去、小人先归位——不停在「我想想」（审查问题 25）。"""
    from digital_human.session import Session

    deck = r"D:\课\函数的极限.pptx"
    pet = object.__new__(PetWindow)
    pet._session = Session()
    pet._voice = _OldVoice()
    pet._voice.history = lambda: [{"role": "user", "content": "刚才那题"}, {"role": "assistant", "content": "答了"}]
    pet._pending_file = None
    pet._prep_waiting = None
    pet._paint_status = lambda: None        # type: ignore[method-assign]
    pet._boot = lambda: None                # type: ignore[method-assign]
    pet._sess().pin(deck)
    pet._state = "thinking"
    pet._bar = SimpleNamespace(set_state=lambda *a, **k: None)
    pet._sess().mark_loaded(deck, (1, 2, 3.0), object())

    pet._restart_voice()

    assert pet._voice_history == [{"role": "user", "content": "刚才那题"}, {"role": "assistant", "content": "答了"}]
    assert pet._state == "idle"


# ---------- 拖入：先应一声、扫完再给准话；按拖入顺序落地（审核 P2-4） ----------


def test_two_drops_land_in_the_order_they_were_dropped() -> None:
    """两批拖入各起一个扫描线程，谁先扫完谁先回来；落地顺序必须还是拖入顺序。

    不排队的话，「第一批的第一份成为当前」会取到后一批的。
    """
    pet = _pet_for_drops()
    landed: list[str] = []
    pet._land_intake = lambda verdict: landed.append(verdict.name)  # type: ignore[method-assign]

    pet._intake_seq = 2
    pet._apply_intake((2, SimpleNamespace(name="第二批")))
    assert landed == [], "2 号先扫完：1 号还没到，先不落地"

    pet._apply_intake((1, SimpleNamespace(name="第一批")))
    assert landed == ["第一批", "第二批"]


def test_a_fully_rejected_drop_never_says_it_was_taken() -> None:
    """全拒收的一批：扫完只说为什么不行，不能先骗一句「✓ 收下了」。"""
    pet = _pet_for_drops()
    notices: list[str] = []
    pet._show_notice = lambda message, **_kw: notices.append(str(message))  # type: ignore[method-assign]

    pet._apply_intake((1, SimpleNamespace(
        files=(), rejects=("老格式的 ppt 我打不开，另存成 pptx 再拖给我",),
        main=None, docs=(), notes=(),
    )))

    assert notices == ["老格式的 ppt 我打不开，另存成 pptx 再拖给我"]
    assert not any("收下" in item for item in notices)


def test_a_fully_accepted_drop_says_so_only_after_the_scan() -> None:
    """都收下了：扫完才说「✓ 收下了」，那句才是准话。"""
    pet = _pet_for_drops()
    notices: list[str] = []
    pet._show_notice = lambda message, **_kw: notices.append(str(message))  # type: ignore[method-assign]
    pet._current_deck = lambda: None                    # type: ignore[method-assign]
    pet._open_prep_panel = lambda: None                 # type: ignore[method-assign]
    pet._refresh_tags = lambda: None                    # type: ignore[method-assign]

    pet._apply_intake((1, SimpleNamespace(
        files=("a.pptx",), rejects=(), main=None, docs=(), notes=(),
    )))

    assert notices == ["✓ 收下了"]


def test_a_duplicate_drop_does_not_flash_taken_before_saying_already_listed() -> None:
    """同一份重复拖入：先喊「✓ 收下了」再改口「已经在清单里」是假的（B12）。"""
    from digital_human.session import Session

    pet = _pet_for_drops()
    pet._session = Session()
    pet._session.add_materials(["a.pptx"])
    notices: list[str] = []
    pet._show_notice = lambda message, **_kw: notices.append(str(message))  # type: ignore[method-assign]
    pet._current_deck = lambda: None                    # type: ignore[method-assign]
    pet._open_prep_panel = lambda: None                 # type: ignore[method-assign]
    pet._refresh_tags = lambda: None                    # type: ignore[method-assign]

    pet._apply_intake((1, SimpleNamespace(
        files=("a.pptx",), rejects=(), main=None, docs=(), notes=(),
    )))

    assert not any("收下" in item and "已经在" not in item for item in notices)
    assert notices == ["这几份已经在清单里了，没有重复加"]
