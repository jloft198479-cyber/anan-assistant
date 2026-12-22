"""横条与抽屉：字幕排期、布局、命中。

这些测试只碰纯逻辑和渲染，不建窗口——真机上"条飘了""点不中"这类问题，
根子都在这里算错了，先在这一层钉死。
"""

from __future__ import annotations

from types import SimpleNamespace

from digital_human import bar as B

NOW = 1000.0


class _FakeField:
    """替身输入框：只记"有没有被叫去提交"和最后一次回填的字。"""

    def __init__(self) -> None:
        self.submitted = 0
        self.text = ""

    def focus(self) -> None:
        pass

    def set_text(self, text: str) -> None:
        self.text = text

    def submit(self) -> None:
        self.submitted += 1


class _FakePopup:
    """替身候选窗：记下每次露脸/换项/收起，不建窗。"""

    def __init__(self) -> None:
        self.shown: list[tuple[tuple[str, ...], int]] = []
        self.selected: list[int] = []
        self.hidden = 0

    def height_for(self, rows: int) -> int:
        return 8 + max(1, rows) * 24

    def move(self, x: int, y: int, w: int, rows: int) -> None:
        self.at = (x, y, w, rows)

    def show(self, items: list[str], index: int) -> None:
        self.shown.append((tuple(items), index))

    def select(self, index: int) -> None:
        self.selected.append(index)

    def hide(self) -> None:
        self.hidden += 1


def _open_bar_with(field: _FakeField) -> B.ChatBar:
    bar = B.ChatBar()
    bar.toggle(NOW)
    bar._input = field            # type: ignore[assignment]
    return bar


def test_subtitle_waits_for_the_first_sound() -> None:
    """句子事件比声音早好几句到；出声之前不许显示字幕，否则它抢话。"""
    bar = B.ChatBar()
    bar.set_state("listening", NOW)
    bar.set_state("thinking", NOW)
    bar.feed_sentence("第一句。")
    bar.feed_sentence("第二句。")

    assert bar._line(NOW)[0] == "我想想…"

    bar.set_state("speaking", NOW)          # 第一块声音响了的时刻
    assert bar._line(NOW)[0] == "第一句。"


def test_subtitle_advances_on_the_playback_clock_not_on_events() -> None:
    """两句都在一瞬送到，但字幕得跟着播放走：说完第一句才轮到第二句。"""
    bar = B.ChatBar()
    bar.set_state("speaking", NOW)
    bar.feed_sentence("一二三四五六七八九十")      # 10 字 ÷ 5.2 字每秒 ≈ 1.9 秒
    bar.feed_sentence("第二句话在这里")

    assert bar._line(NOW)[0] == "一二三四五六七八九十"
    assert bar._line(NOW + 0.5)[0] == "一二三四五六七八九十"
    assert bar._line(NOW + 2.6)[0] == "第二句话在这里"


def test_subtitle_holds_three_seconds_then_gives_the_page_back() -> None:
    """说完不立刻抹掉：留 3 秒让人看完，再交还页码（还要闪两下）。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("speaking", NOW)
    bar.feed_sentence("分母是平均分成的份数。")
    bar.set_state("idle", NOW + 3.0)

    assert bar._line(NOW + 3.5)[0] == "分母是平均分成的份数。"
    assert bar._line(NOW + 6.5)[0] == "《分数》 · 第 12 页"


def test_a_short_answer_never_holds_the_full_text() -> None:
    """短答全念完：条上只留最后一句，不冒出全文，更不另开窗。

    答案末尾多一个空格、句子被 strip 掉——裸 len 相减会把它误判成"没念完"，
    本用例必须能红。
    """
    bar = B.ChatBar()
    bar.set_state("speaking", NOW)
    bar.feed_sentence("你想聊哪方面的?")
    bar.set_answer("你想聊哪方面的? ", "你想聊哪方面的?")
    bar.set_state("idle", NOW + 3.0)

    text, _tone = bar._line(NOW + 3.5)
    assert text == "你想聊哪方面的?"
    assert "▶" not in text


def test_a_multi_sentence_short_answer_is_not_cut_short() -> None:
    """"A。 B。"两句全念完：不许因为句间空格被判成没念完，白占条 30 秒。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("speaking", NOW)
    bar.feed_sentence("A。")
    bar.feed_sentence("B。")
    bar.set_answer("A。 B。", "A。B。")     # SentenceBuffer 把句间空格 strip 了
    bar.set_state("idle", NOW + 1.0)

    text, _tone = bar._line(NOW + 1.5)
    assert text == "B。"
    assert "▶" not in text
    assert bar._line(NOW + 1.0 + B.HOLD_S + 1.0)[0] == "《分数》 · 第 12 页"


def test_citations_are_held_after_the_answer_ends() -> None:
    """说完后把出处（参考：第几页/哪份资料）亮几秒，不念出来。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("speaking", NOW)
    bar.feed_sentence("分母是平均分成的份数。")
    bar.set_refs("参考：第 3 页、《教材》")
    bar.set_state("idle", NOW + 3.0)

    assert bar._line(NOW + 3.5)[0] == "参考：第 3 页、《教材》"
    assert bar._line(NOW + 3.0 + B.REFS_HOLD_S + 0.5)[0] == "《分数》 · 第 12 页"


def test_a_new_question_clears_last_turns_citations() -> None:
    bar = B.ChatBar()
    bar.set_state("speaking", NOW)
    bar.set_refs("参考：第 3 页")
    bar.set_state("thinking", NOW + 1.0)
    assert bar._speech.refs == ""


def test_a_long_answer_keeps_the_unspoken_part_on_the_same_bar() -> None:
    """600 字念完、全文 1600 字：条上留全文，▶ 标在念到的位置，滚轮翻到尾巴。"""
    bar = B.ChatBar()
    full = "字" * 1600
    bar.set_state("speaking", NOW)
    bar.set_answer(full, full[:600])
    bar.set_state("idle", NOW + 1.0)

    text, _tone = bar._line(NOW + 1.5)
    assert text == full[:600] + " ▶ " + full[600:]
    assert "▶" in text

    start = bar._marquee_offset(text, NOW + 1.5)
    assert start > 0, "一上来就停在 ▶，没念的部分在眼前"
    bar._on_wheel(-1)                    # 往下滚一格
    assert bar._marquee_offset(text, NOW + 2.0) > start
    for _ in range(500):                 # 一路滚到底
        bar._on_wheel(-1)
    assert bar._marquee_offset(text, NOW + 2.0) == max(
        0, int(B.font(B.TEXT_PX).getlength(text)) - B.TEXT_W
    )


def test_the_full_text_gives_the_page_back_after_its_time() -> None:
    """没念完的字看完就交还页码，不永久压着课件位。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("speaking", NOW)
    bar.set_answer("字" * 1600, "字" * 600)
    bar.set_state("idle", NOW + 1.0)

    assert bar._line(NOW + 2.0)[0].endswith("字" * 20)
    assert bar._line(NOW + 1.0 + B.ANSWER_HOLD_S + 1.0)[0] == "《分数》 · 第 12 页"


def test_an_answer_nobody_heard_stays_on_the_bar() -> None:
    """没配语音、合成挂了：这一轮一个音都没有，字就是全部输出，整段当「没念完」留下。

    字幕只跟着「正在说」走，而「正在说」是第一块声音触发的——没出声就一个字都不显示，
    「语音合成失败，这一轮只显示文字」成了句空话。本用例必须能红。
    """
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("thinking", NOW)
    bar.feed_sentence("分母是平均分成的份数。")
    bar.set_answer("分母是平均分成的份数。", "分母是平均分成的份数。")
    bar.set_state("idle", NOW + 1.0)

    assert bar._line(NOW + 1.5) == ("分母是平均分成的份数。", "ink")
    assert bar._line(NOW + 1.0 + B.ANSWER_HOLD_S + 1.0) == ("《分数》 · 第 12 页", "dim")


def test_unheard_text_stays_even_if_the_bar_went_idle_first() -> None:
    """扬声器打不开：每块声音都报错，条在收口前就已经是待机，不会再有「转待机」那一拍。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("thinking", NOW)
    bar.feed_sentence("分母是平均分成的份数。")
    bar.set_state("idle", NOW + 0.5)
    bar.set_answer("分母是平均分成的份数。", "分母是平均分成的份数。", NOW + 1.0)

    assert bar._line(NOW + 1.5) == ("分母是平均分成的份数。", "ink")
    assert bar._line(NOW + 1.0 + B.ANSWER_HOLD_S + 1.0) == ("《分数》 · 第 12 页", "dim")


def test_notice_beats_everything_then_hands_back() -> None:
    """刚发生的事最要紧：4 秒内盖住字幕，4 秒后自己退回去。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("speaking", NOW)
    bar.feed_sentence("这是它正在说的话。")
    bar.notice("已经忘了这份课件", NOW)

    assert bar._line(NOW + 0.1) == ("已经忘了这份课件", "honey")
    assert bar._line(NOW + 4.5)[0] == "这是它正在说的话。"


def test_a_notice_can_ask_for_more_time() -> None:
    """书目这类要看清的内容，4 秒不够；时长由递过来的人定。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.notice("参考书就位：教材、教案", NOW, seconds=12.0)

    assert bar._line(NOW + 8.0)[0] == "参考书就位：教材、教案"
    assert bar._line(NOW + 12.5)[0] == "《分数》 · 第 12 页"


def test_pressing_the_mic_never_changes_the_layout() -> None:
    """按住说话只准变颜色，一个像素都不许动；也不许把输入条顶出来。"""
    bar = B.ChatBar()
    before = bar.render(NOW).size

    bar.set_state("listening", NOW)
    bar.set_recording(True, NOW)

    assert bar.render(NOW).size == before
    assert bar.open is False, "按住说话不许把输入条/面板顶开"


def test_recording_makes_the_mic_gold_and_the_text_ink() -> None:
    """金＝它在动、红＝唯一告警色；同一时刻一条上最多一个彩色元素。"""
    bar = B.ChatBar()
    bar.set_base("《分数》 · 第 12 页", "dim")
    bar.set_state("listening", NOW)
    bar.set_recording(True, NOW)
    bar.tick(NOW) if bar._win is not None else None

    image = bar.render(NOW)
    # 取圆里靠边的一点：正中心是那个深色话筒图标，不是底色
    mic = image.getpixel((B.MARGIN + B.MIC_L + 4, B.MARGIN + B.TAG_TOP + B.BAR_H // 2))
    assert mic[:3] == B.GOLD[:3], "录音时话筒要是金的"
    assert bar._line(NOW) == ("正在听…", "ink"), "金给了话筒，字就退回奶白"


def test_panel_toggles_instantly() -> None:
    """点箭头就开、再点就关，条本身不长高（长高就会挡住脚下的课件）。"""
    bar = B.ChatBar()
    bar.toggle(NOW)
    assert bar.open is True

    bar.toggle(NOW + 1.0)
    assert bar.open is False


def test_flipping_up_keeps_the_bar_where_it_was() -> None:
    """贴屏幕底往上翻的时候，动的只有输入条/面板的方向，条不许挪窝。"""
    bar = B.ChatBar()

    small = bar.place_of(100, 10, 282, 317, screen_h=2000)     # 脚下有地方
    assert small[2] == "down"

    bar.toggle(NOW)
    low = bar.place_of(100, 10, 282, 317, screen_h=400)        # 贴底：放不下面板
    assert low[2] == "up"
    assert low[:2] == small[:2], "方向可以翻，条的位置不能动"


def test_bar_sits_centred_under_the_character() -> None:
    bar = B.ChatBar()
    left, top, _ = bar.place_of(100, 200, 282, 317)
    assert left == 100 + (282 - B.BAR_W) // 2
    assert top == 200 + 317 - 2


def test_closed_bar_does_not_query_the_monitor(monkeypatch) -> None:
    """条收着时每帧不用去问屏幕可用区——展开才需要判断朝上还是朝下（N4）。"""
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(
        B, "work_area_at",
        lambda x, y: calls.append((x, y)) or (0, 0, 1920, 1080),
    )
    bar = B.ChatBar()
    bar.place_of(100, 200, 282, 317)
    assert calls == []
    bar.toggle(NOW)
    bar.place_of(100, 200, 282, 317)
    assert len(calls) == 1


def test_hit_test_finds_mic_arrow_and_blank_space() -> None:
    bar = B.ChatBar()
    # 条的上沿不再等于 MARGIN：上面还压着一行文件标签（TAG_TOP）
    bar_top = B.MARGIN + B.TAG_TOP
    cy = bar_top + B.BAR_H // 2

    assert bar._hit(B.MARGIN + B.MIC_L + B.MIC_D // 2, cy) == "mic"
    assert bar._hit(B.MARGIN + B.BAR_W - 10, cy) == "arrow"

    # 箭头视觉只有 22px，热区放宽到 56px
    assert bar._hit(B.MARGIN + B.BAR_W - 40, cy) == "arrow"
    assert bar._hit(B.MARGIN + 120, cy) == "text"

    # 条外面的透明区必须点不中，否则会挡住老师点课件
    assert bar._hit(B.MARGIN + 120, bar_top + B.BAR_H + 40) == ""

    # 拉开后输入条贴着条：那一块算 "strip"，点上去把键盘交给输入框
    bar.toggle(NOW)
    assert bar._hit(B.MARGIN + 120, bar_top + B.BAR_H + 40) == "strip"


def test_clicking_the_text_opens_the_input() -> None:
    """一整条都是开合热区：想回看的人会先戳那行字，不必先找那个小箭头。"""
    bar = B.ChatBar()
    toggled: list[str] = []
    bar.on_toggle = lambda: toggled.append("toggle")
    cy = B.MARGIN + B.TAG_TOP + B.BAR_H // 2

    bar._on_click(B.MARGIN + 120, cy)
    bar._on_release(B.MARGIN + 120, cy)
    assert toggled == ["toggle"]

    ax = B.MARGIN + B.BAR_W - 10
    bar._on_click(ax, cy)
    bar._on_release(ax, cy)
    assert toggled == ["toggle", "toggle"]


def test_input_field_keeps_the_same_numbers_for_draw_and_place() -> None:
    """画的和摆的是同一份数：输入框一格，别再各算一套。"""
    fx, fy, fw, fh = B.input_field()

    # 没有「+」了：输入框直接顶着左边留白起
    assert fx == B.DRAWER_PAD
    assert fy == B.INPUT_STRIP_PAD
    assert fw == B.BAR_W - fx - B.DRAWER_PAD
    assert fh == B.INPUT_H
    # 输入条和胶囊一样高：两块的上下节奏才一致
    assert B.INPUT_STRIP_H == B.BAR_H


def test_typing_slash_lists_the_public_commands() -> None:
    """打 `/` 就出候选；继续打只留匹配的那条；没匹配就收起。"""
    bar = B.ChatBar()
    popup = _FakePopup()
    bar._popup = popup

    bar._on_text("/")
    assert popup.shown[-1] == (("重来",), -1), "只打斜杠时不许默认选中"

    bar._on_text("/重")
    assert popup.shown[-1][0] == ("重来",)
    assert popup.shown[-1][1] == 0, "打了前缀、只剩一条：直接选中，回车即走"

    bar._on_text("/清")
    assert popup.hidden >= 1, "清空已砍（D34），不再是命令就不该挂着候选窗"

    bar._on_text("重来")
    assert popup.hidden >= 1, "没有斜杠就不该挂着候选窗"


def test_bare_slash_with_one_command_runs_nothing() -> None:
    """命令只剩一条时更要守住：只打个 `/` 就回车，不许把"重来"顺手跑掉。

    砍掉 `/清空` 之后候选就一条，旧规则"只剩一条就默认选中"会让 `/` + 回车
    直接忘掉当前这份——这条锁钉住那个脚枪不许回来。
    """
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/")

    assert bar._cmd_index == -1
    assert bar._on_key(B.VK_RETURN) is True
    assert field.submitted == 0
    assert field.text == ""


def _three_candidates(monkeypatch) -> tuple[str, ...]:
    """候选窗的逻辑要有第二行才测得动：命令只剩一条，这里临时给三条假的。

    方向键绕回、点第二行执行、重摆位置不抹掉选中——这些和"产品里有几条命令"
    无关，不该因为砍掉 `/清空` 就一起失去覆盖。
    """
    from digital_human import commands

    names = ("甲命令", "乙命令", "丙命令")
    monkeypatch.setattr(commands, "PUBLIC", names)
    return names


def test_arrow_keys_move_the_command_selection(monkeypatch) -> None:
    names = _three_candidates(monkeypatch)
    bar = B.ChatBar()
    popup = _FakePopup()
    bar._popup = popup
    bar._on_text("/")
    assert popup.shown[-1][0] == names

    assert bar._on_key(B.VK_DOWN) is True
    assert popup.selected == [0], "列表刚出来时没有选中项，第一次按 ↓ 从第一条开始"
    assert bar._on_key(B.VK_DOWN) is True
    assert popup.selected == [0, 1]
    assert bar._on_key(B.VK_UP) is True
    assert popup.selected == [0, 1, 0]
    assert bar._on_key(B.VK_UP) is True, "到头要绕回最后一条"
    assert popup.selected[-1] == len(names) - 1


def test_bare_slash_enter_runs_nothing(monkeypatch) -> None:
    """只打了个 `/` 就回车：列表刚出来、什么都没选，不许拿第一条开刀。"""
    _three_candidates(monkeypatch)
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/")

    assert bar._on_key(B.VK_RETURN) is True, "这一下归候选窗管，别原样交出去"
    assert field.submitted == 0
    assert field.text == ""


def test_typing_a_prefix_makes_enter_run_the_match(monkeypatch) -> None:
    """打了前缀就只剩一条：这条默认选中，回车直接执行，不用再打两个字。"""
    names = _three_candidates(monkeypatch)
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/乙")

    assert bar._cmd_index == 0
    assert bar._on_key(B.VK_RETURN) is True
    assert field.text == f"/{names[1]}"
    assert field.submitted == 1


def test_clicking_a_candidate_runs_that_command(monkeypatch) -> None:
    """鼠标点候选行就执行那一行——不用先按方向键，也不用把命令名打完。"""
    names = _three_candidates(monkeypatch)
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/")

    bar._pick_command(1)

    assert field.text == f"/{names[1]}"
    assert field.submitted == 1


def test_mouse_pick_survives_the_next_frame(monkeypatch) -> None:
    """鼠标点候选行后，下一帧重摆位置不许把选中项拨回去。

    真机上条每帧都跟着桌宠走一遍，`_place_popup` 会按 `_cmd_index` 重设列表的
    选中项。系统列表把"点中了哪行"报回来时必须写回同一份状态，否则点完到松手
    之间那一帧就把选中抹回旧值——点哪行都白点。
    """
    names = _three_candidates(monkeypatch)
    field = _FakeField()
    bar = _open_bar_with(field)
    popup = _FakePopup()
    bar._popup = popup
    bar._on_text("/")
    assert bar._cmd_index == -1, "只打斜杠时列表默认不选"

    bar._popup_selected(1)               # 系统列表报：点中了第二行
    bar._place_popup()                   # 下一帧照常重摆
    assert popup.shown[-1][1] == 1, "重摆位置不许把选中拨回 -1"

    assert bar._on_key(B.VK_RETURN) is True
    assert field.text == f"/{names[1]}"
    assert field.submitted == 1


def test_selection_does_not_survive_a_new_list(monkeypatch) -> None:
    """上次选中了最后一条，Esc 收起再打 `/`：不能一回车又把那条跑了。"""
    _three_candidates(monkeypatch)
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/")
    bar._on_key(B.VK_DOWN)
    bar._on_key(B.VK_DOWN)
    assert bar._cmd_index == 1

    bar._on_key(B.VK_ESCAPE)             # 收起列表
    bar._on_text("/")                    # 重新打斜杠
    assert bar._cmd_index == -1
    assert bar._on_key(B.VK_RETURN) is True
    assert field.submitted == 0, "重新打开的列表必须从'没选中'开始"


def test_command_popup_flips_up_instead_of_running_off_the_screen(monkeypatch) -> None:
    """脚下没地方时候选窗翻到输入框上方，不能掉出屏幕外。"""
    bar = B.ChatBar()
    bar._win = SimpleNamespace(x=100, y=500)      # type: ignore[assignment]
    bar._open = True
    bar._orient = "down"
    bar._cmd_items = ["重来", "清空"]
    popup = _FakePopup()
    bar._popup = popup
    monkeypatch.setattr(B, "work_area_at", lambda _x, _y: (0, 0, 1920, 650))

    bar._place_popup()

    input_top = 500 + bar._strip_top_in_buffer() + B.INPUT_STRIP_PAD
    assert popup.at[1] < input_top, "下面放不下，就翻到输入框上面"
    assert popup.at[1] + popup.height_for(3) <= 650


def test_drawer_opens_upward_by_the_secondary_screen_bottom(monkeypatch) -> None:
    """抽屉朝向按桌宠脚下那块屏的下沿算，不按主屏（D5）。

    副屏比主屏矮时，拿主屏高度判断会说"下面还有地方"，抽屉就一头扎到屏幕外。
    """
    bar = B.ChatBar()
    bar._open = True
    monkeypatch.setattr(B, "work_area_at", lambda _x, _y: (0, 0, 1920, 500))

    _, bar_top, orient = bar.place_of(100, 400, 240, 80, None)

    assert bar_top == 478
    assert orient == "up"


def test_command_popup_flips_down_when_the_screen_top_is_in_the_way(monkeypatch) -> None:
    """副屏挂在上方时，候选窗翻到输入框下面；按主屏原点判断会翻到屏幕外（D5）。"""
    bar = B.ChatBar()
    bar._win = SimpleNamespace(x=100, y=100)      # type: ignore[assignment]
    bar._open = True
    bar._orient = "up"
    bar._cmd_items = ["重来", "清空"]
    popup = _FakePopup()
    bar._popup = popup
    monkeypatch.setattr(B, "work_area_at", lambda _x, _y: (0, 120, 1920, 650))

    bar._place_popup()

    input_top = 100 + bar._strip_top_in_buffer() + B.INPUT_STRIP_PAD
    assert popup.at[1] >= input_top, "上面被屏顶挡住，就该翻到下面"


def test_tag_tip_stays_on_the_secondary_monitor(monkeypatch) -> None:
    """标签提示跟着标签所在那块屏夹：副屏坐标是负的，别被拽回主屏（D5）。"""
    made: list[tuple[int, int]] = []

    class _FakeTip:
        def __init__(self, width, height, x, y, name, **kw) -> None:
            made.append((width, x))
            self.x, self.y = x, y

        def push(self, image) -> None:
            pass

        def raise_topmost(self) -> None:
            pass

        def resize(self, width, height) -> None:
            pass

        def move(self, x, y) -> None:
            self.x, self.y = x, y

        def destroy(self) -> None:
            pass

    bar = B.ChatBar()
    bar._win = SimpleNamespace(x=-1900, y=300)      # type: ignore[assignment]
    bar._tag_layout = lambda: [("tag1", (1800, 20, 40, 20))]   # type: ignore[method-assign]
    monkeypatch.setattr(B, "work_area_at", lambda _x, _y: (-1920, 0, 0, 1040))
    monkeypatch.setattr(B, "LayeredWindow", _FakeTip)

    bar._show_tip("第 1 页.pptx", "tag1")

    width, x = made[0]
    assert x >= -1920 + 8
    assert x + width <= -8


def test_enter_runs_the_selected_command() -> None:
    """回车＝把选中的那条填成 `/重来` 再交出去，走原来的提交路。"""
    field = _FakeField()
    bar = _open_bar_with(field)
    bar._popup = _FakePopup()
    bar._on_text("/重")

    assert bar._on_key(B.VK_RETURN) is True
    assert field.text == "/重来"
    assert field.submitted == 1


def test_escape_only_closes_the_command_list() -> None:
    """Esc 先关候选列表；列表没开时才轮到收起面板。"""
    bar = _open_bar_with(_FakeField())
    bar.on_toggle = lambda: None
    bar._popup = _FakePopup()
    bar._on_text("/")

    assert bar._on_key(B.VK_ESCAPE) is True
    assert bar.open is True, "列表的第一下 Esc 不许把面板也关了"
    assert bar._on_key(B.VK_ESCAPE) is False, "列表没了，Esc 交回输入框原路"


def test_drag_hint_comes_back_after_an_old_notice_expired() -> None:
    """拖文件悬停时那句「松手，我收下」不能被一次旧提示永久顶掉。

    `_notice` 这个字段过了 4 秒也不会被清空（只按时间判失效）。如果"有没有提示过"
    被拿去当"现在有没有提示"，第一次投课件之后悬停就再也不出话了。
    """
    bar = B.ChatBar()
    bar.notice("✓ 收下了", NOW)              # 先发生过一次提示
    bar.hint("松手，我收下")

    assert bar._line(NOW + 1.0)[0] == "✓ 收下了", "提示还没到点，它该压着 hint"
    assert bar._line(NOW + 5.0)[0] == "松手，我收下", "提示过期之后 hint 必须回来"


def test_click_slop_grows_with_display_scaling(monkeypatch) -> None:
    """150% 屏上条还是 300px，手抖的物理距离更小，阈值得跟着缩放走。

    否则"想点一下"会先撞上拖动阈值，把整只桌宠拖走。
    """
    bar = B.ChatBar()
    bar._win = SimpleNamespace(hwnd=1)        # type: ignore[assignment]
    monkeypatch.setattr(B, "window_scale", lambda _hwnd: 1.0)
    assert bar._slop() == B.CLICK_SLOP
    monkeypatch.setattr(B, "window_scale", lambda _hwnd: 1.5)
    assert bar._slop() == B.CLICK_SLOP * 1.5


def test_pointer_turns_into_a_hand_over_clickable_things(monkeypatch) -> None:
    """能点的东西出手型、空白回箭头；条外面一定回箭头。

    不做缓存：光标从别的窗口移回来时也要重设，否则屏幕上会留着别人的形状。
    """
    bar = B.ChatBar()
    said: list[bool] = []
    monkeypatch.setattr(B, "set_pointer", said.append)
    cy = B.MARGIN + B.TAG_TOP + B.BAR_H // 2

    bar._on_cursor(B.MARGIN + 150, cy)                       # 那行字（开合热区）
    bar._on_cursor(B.MARGIN + B.MIC_L + 2, cy)               # 话筒
    bar._on_cursor(B.MARGIN + 150, B.MARGIN + B.TAG_TOP + B.BAR_H + 20)  # 条下面的透明区
    assert said == [True, True, False]


def test_every_ask_about_the_cursor_gets_an_answer(monkeypatch) -> None:
    """系统每问一次就要答一次，哪怕答案和上次一样——缓存会把光标坑在别的窗口上。"""
    bar = B.ChatBar()
    said: list[bool] = []
    monkeypatch.setattr(B, "set_pointer", said.append)
    cy = B.MARGIN + B.TAG_TOP + B.BAR_H // 2

    bar._on_cursor(B.MARGIN + 150, cy)
    bar._on_cursor(B.MARGIN + 160, cy)      # 同一块区域，答案一样
    assert said == [True, True]


def test_holding_the_mic_does_not_leave_a_stale_button_pressed() -> None:
    """按住话筒说完松手，不能把"话筒"这笔账留到下一次松手去结。"""
    bar = B.ChatBar()
    bar.on_release = lambda: None
    cy = B.MARGIN + B.TAG_TOP + B.BAR_H // 2

    bar._on_click(B.MARGIN + B.MIC_L + 2, cy)
    assert bar._mic_down is True
    bar._on_release(B.MARGIN + B.MIC_L + 2, cy)
    assert bar._pressed == ""


def test_pressing_a_button_shows_up_in_the_frame() -> None:
    """按下必须当场看得出来：箭头按下要变金，不是松手才突然发生。"""
    bar = B.ChatBar()
    idle = bar.render(NOW).tobytes()
    bar._pressed = "arrow"
    assert bar.render(NOW).tobytes() != idle, "箭头按下，画面一个像素都没变"


def test_typing_lights_the_input_rim() -> None:
    """键盘进了输入框，那一圈边要当场亮起来；走了就退回原来的色。

    「金＝它在响应」是这条上唯一的状态语言：录音时话筒金、按下箭头变金，
    输入框聚焦也该是同一回事，而不是再发明一个颜色。
    """
    bar = B.ChatBar()
    bar._open = True
    idle = bar.render(NOW).tobytes()

    bar._input_focused()
    assert bar.render(NOW).tobytes() != idle, "聚焦了，输入框边上没有任何变化"

    bar._input_blurred()
    assert bar.render(NOW).tobytes() == idle, "焦点走了，边圈没退回去"


def test_drag_threshold_is_fixed_at_the_moment_of_pressing(monkeypatch) -> None:
    """阈值在按下那一下就定死。

    拖动中不再问系统 DPI（每移一个像素问一次太浪费），中途跨屏也不改判——
    这一下按的是哪块屏，就按哪块屏的尺度算。
    """
    bar = B.ChatBar()
    # 按下会立刻重画一帧（按下态要当场看得见），所以假窗口得能收帧
    bar._win = SimpleNamespace(               # type: ignore[assignment]
        hwnd=1, x=0, y=0,
        set_hit_map=lambda _alpha: None,
        push=lambda _bgra: None,
    )
    monkeypatch.setattr(B, "cursor_pos", lambda: (500, 500))
    monkeypatch.setattr(B, "window_scale", lambda _hwnd: 1.0)
    cy = B.MARGIN + B.TAG_TOP + B.BAR_H // 2

    bar._slop_px = 99.0                       # 故意留个脏值，看按下会不会重算
    bar._on_click(B.MARGIN + 150, cy)
    assert bar._slop_px == B.CLICK_SLOP

    monkeypatch.setattr(B, "window_scale", lambda _hwnd: 2.0)
    assert bar._slop() == B.CLICK_SLOP * 2        # 现在问会变成两倍
    assert bar._slop_px == B.CLICK_SLOP           # 但这一笔的判据不许改


# ---------- 文件标签条（语音条上方那一行） ----------


def _tagged(chips: list[str], deck: str | None = None) -> B.ChatBar:
    from digital_human import tags

    bar = B.ChatBar()
    bar.set_tags(tags.row(chips, deck))
    return bar


def test_the_window_grows_exactly_one_label_row() -> None:
    """标签条是"另起一行"，不占语音条本身：宽不变，高只多 TAG_TOP。"""
    assert B.WIN_W == B.BAR_W + B.MARGIN * 2 == 284
    assert B.WIN_H == 142
    assert B.TAG_TOP == 30


def test_the_bar_itself_does_not_move_on_screen() -> None:
    """条还是贴在角色脚下：多出来的 30px 全在上方，条的位置不动。"""
    bar = B.ChatBar()
    bar.set_tags(__import__("digital_human.tags", fromlist=["tags"]).row(["a.md"]))
    assert bar._bar_top_in_buffer() == B.MARGIN + B.TAG_TOP
    assert bar._labels_top_in_buffer() == B.MARGIN
    # 朝上开时输入条先占顶部，标签跟着让一格，谁也不压谁
    bar._orient = "up"
    assert bar._labels_top_in_buffer() == B.MARGIN + B.INPUT_STRIP_H + B.DRAWER_GAP
    assert (
        bar._bar_top_in_buffer()
        == bar._labels_top_in_buffer() + B.TAG_TOP + B.INPUT_STRIP_H + B.DRAWER_GAP
    )


def test_an_empty_lesson_draws_nothing_above_the_bar() -> None:
    bar = B.ChatBar()
    bar.set_tags(__import__("digital_human.tags", fromlist=["tags"]).row([]))
    frame = bar.render(NOW)
    band = frame.crop((B.MARGIN, B.MARGIN, B.MARGIN + B.BAR_W, B.MARGIN + B.TAG_H - 8))
    assert band.getbbox() is None, "没有标签时那一行必须是空的"


def test_tags_are_actually_painted_above_the_bar() -> None:
    bar = _tagged(["D:/课/教案.md", "D:/课/7.2.pptx"], "D:/课/7.2.pptx")
    frame = bar.render(NOW)
    band = frame.crop((B.MARGIN, B.MARGIN, B.MARGIN + B.BAR_W, B.MARGIN + B.TAG_H))
    assert band.getbbox() is not None


def test_clicking_a_tag_asks_to_switch_the_deck() -> None:
    bar = _tagged(["D:/课/教案.md", "D:/课/书.pdf"], "D:/课/书.pdf")
    picked: list[str] = []
    bar.on_tag = picked.append
    x, y, _w, _h = bar._tag_layout()[-1][1]      # 最后一个框：第二枚标签
    bar._on_click(x + 2, y + 2)
    bar._on_release(x + 2, y + 2)
    assert picked == ["D:/课/教案.md"]


def test_clicking_the_cross_removes_instead_of_switching() -> None:
    """错号和标签贴在一起，点错号只能删，不能顺手把课本也换了。"""
    bar = _tagged(["D:/课/教案.md", "D:/课/书.pdf"], "D:/课/书.pdf")
    picked: list[str] = []
    removed: list[str] = []
    bar.on_tag = picked.append
    bar.on_untag = removed.append
    boxes = dict(bar._tag_layout())
    x, y, w, _h = boxes["tag1"]                  # 第二枚：教案.md
    bar._on_click(x + w - 4, y + B.TAG_H // 2)   # 点在右端的错号上
    bar._on_release(x + w - 4, y + B.TAG_H // 2)
    assert removed == ["D:/课/教案.md"]
    assert picked == []


def test_the_count_chip_opens_the_full_list() -> None:
    bar = _tagged([f"D:/课/资料{index}.md" for index in range(9)])
    asked: list[bool] = []
    bar.on_more = lambda: asked.append(True)
    x, y, _w, _h = dict(bar._tag_layout())["tagmore"]
    bar._on_click(x + 2, y + 2)
    bar._on_release(x + 2, y + 2)
    assert asked == [True]


def test_hovering_a_tag_is_a_hand_and_a_blank_row_is_not() -> None:
    bar = _tagged(["D:/课/教案.md"])
    x, y, _w, _h = dict(bar._tag_layout())["tag0"]
    assert B._is_tag(bar._hit(x + 2, y + 2)) is True
    assert B._is_tag(bar._hit(B.MARGIN + 5, y + B.TAG_H + 1)) is False


def test_the_cross_only_shows_up_when_the_mouse_is_on_that_tag() -> None:
    """错号不常驻：鼠标贴近才出现，否则一排 × 比标签本身还显眼。"""
    bar = _tagged(["D:/课/教案.md", "D:/课/书.pdf"])
    plain = bar.render(NOW).crop((0, B.MARGIN, B.WIN_W, B.MARGIN + B.TAG_H - 8))
    bar._hover = "tag0"
    hovered = bar.render(NOW).crop((0, B.MARGIN, B.WIN_W, B.MARGIN + B.TAG_H - 8))
    assert hovered.tobytes() != plain.tobytes()


def test_the_bubble_waits_four_tenths_of_a_second() -> None:
    """划过去不算：贴着不动 0.4 秒才弹全名，否则一路划一路弹。"""
    bar = _tagged(["D:/课/七年级上册第一单元教案.docx"])
    shown: list[str] = []
    bar._show_tip = lambda text, control: shown.append(text)   # type: ignore[method-assign]

    bar._hover = "tag0"
    bar._hover_tick(NOW)
    bar._hover_tick(NOW + 0.2)
    assert shown == []
    bar._hover_tick(NOW + 0.39)
    assert shown == []
    bar._hover_tick(NOW + 0.5)
    assert shown == ["七年级上册第一单元教案.docx"]


def test_the_bubble_closes_as_soon_as_the_mouse_leaves() -> None:
    bar = _tagged(["D:/课/教案.md"])
    closed: list[bool] = []
    bar._hide_tip = lambda: closed.append(True)                # type: ignore[method-assign]
    bar._hover = "tag0"
    bar._hover_tick(NOW)
    bar._hover = ""
    bar._hover_tick(NOW + 5)
    assert closed


def test_the_count_bubble_says_it_in_words() -> None:
    bar = _tagged([f"D:/课/资料{index}.md" for index in range(9)])
    assert "还有" in bar._tip_label("tagmore")
    assert bar._tip_label("tag0").endswith(".md")


def test_a_full_row_never_spills_out_of_the_window() -> None:
    """三枚满 5 字的标签加起来比条还宽：放不下的退进「+N」，不许画到窗口外被裁。

    实测过：三枚 88px 的标签右边界到 276，而条只到 272——最后那枚会被窗口
    切掉半个字。半个标签比不显示更难看。
    """
    bar = _tagged([
        "D:/课/七年级上册教案.docx", "D:/课/教材全解.pdf", "D:/课/第一单元试卷.pptx",
    ])
    boxes = [(key, rect) for key, rect in bar._tag_layout() if not key.startswith("tagx")]
    right = max(x + w for _key, (x, _y, w, _h) in boxes)
    assert right <= B.MARGIN + B.BAR_W
    # 挤掉的那几份得有个去处，不能凭空消失
    assert any(key == "tagmore" for key, _rect in boxes)


def test_a_short_row_keeps_all_three_and_no_count() -> None:
    """名字短的时候三枚都放得下：别为了保守把正常的也塞进 +N。"""
    bar = _tagged(["D:/课/7.2.pptx", "D:/课/教材.md", "D:/课/试卷.pdf"])
    boxes = [key for key, _rect in bar._tag_layout()]
    assert "tag2" in boxes
    assert "tagmore" not in boxes


# ---------- 层级：标签必须压在人物前面 ----------


def _bar_with_fake_window() -> tuple[B.ChatBar, list[int]]:
    placed: list[int] = []
    bar = B.ChatBar()
    bar._win = SimpleNamespace(hwnd=111, place_above=placed.append)
    return bar, placed


def test_the_bar_climbs_back_above_the_character(monkeypatch) -> None:
    """两个窗口都是 TOPMOST，谁最后置顶谁在上：人物一拖一放就可能翻过去。

    翻过去就是用户看到的那一幕——标签被人物挡在背后。所以顺序不对时，
    条必须自己爬回来，而且只插到人物正上方：抬到置顶队列最前头会顺手盖住
    先开着的设置窗。
    """
    from digital_human import bar as bar_module

    bar, placed = _bar_with_fake_window()
    monkeypatch.setattr(bar_module, "window_is_above", lambda _a, _b: False)

    bar.keep_above(222)

    assert placed == [222]


def test_a_correct_order_is_not_touched(monkeypatch) -> None:
    """顺序本来就对：一次都不许动。每帧置顶会让画面闪，也白烧 CPU。"""
    from digital_human import bar as bar_module

    bar, placed = _bar_with_fake_window()
    monkeypatch.setattr(bar_module, "window_is_above", lambda _a, _b: True)

    bar.keep_above(222)

    assert placed == []


def test_without_a_window_or_a_character_it_does_nothing(monkeypatch) -> None:
    """没窗口（还没建）或者没人物句柄：不报警，也不乱调 API。"""
    from digital_human import bar as bar_module

    bar, placed = _bar_with_fake_window()
    monkeypatch.setattr(bar_module, "window_is_above", lambda _a, _b: False)

    bar.keep_above(0)

    bare = B.ChatBar()
    bare.keep_above(222)

    assert placed == []


def test_a_rejected_submit_keeps_the_typed_text() -> None:
    """门挡回去（语音没起来 / 课件还在读）：字要留在框里，别让老师白打一遍（审查问题 30）。

    只测 `InputLine.submit` 那段判断：不建窗，用替身顶掉读字/清空。
    """
    from digital_human.composer import InputLine

    line = object.__new__(InputLine)
    state = {"text": "这道题怎么讲", "cleared": 0}
    line.text = lambda: state["text"]                       # type: ignore[method-assign]
    line.clear = lambda: state.update(text="", cleared=state["cleared"] + 1)  # type: ignore[method-assign]

    sent: list[str] = []
    line._on_submit = lambda text: sent.append(text) or False   # 门挡回去
    line.submit()
    assert sent == ["这道题怎么讲"]
    assert state == {"text": "这道题怎么讲", "cleared": 0}, "被拒了还把字清掉了"

    line._on_submit = lambda text: sent.append(text) or True    # 受理了
    line.submit()
    assert state["cleared"] == 1 and state["text"] == ""


# ---------- 一个字都没听到时的条上表现（2026-12-21 审核 P3-5 / P3-6） ----------


def test_the_answer_starts_at_the_beginning_when_nobody_heard_it() -> None:
    """一个字都没听到：没有「念到哪儿」可标，条上从开头看起，滚轮照常能翻。"""
    bar = B.ChatBar()
    bar.set_state("thinking", NOW)
    bar.set_answer("字" * 1600, "字" * 600)

    text = bar._speech.answer_text()
    assert text == "字" * 1600
    assert "▶" not in text
    assert bar._answer_offset(text) == 0, "没有 ▶ 可停：先看开头"
    bar._on_wheel(-1)
    assert bar._answer_offset(text) > 0, "滚轮还能往后翻"


def test_heard_audio_is_false_until_the_first_chunk_really_plays() -> None:
    """送进合成的不算听到：第一块声音真响了才算。"""
    bar = B.ChatBar()
    bar.set_state("thinking", NOW)
    assert bar.heard_audio() is False
    bar.set_state("speaking", NOW + 0.1)
    assert bar.heard_audio() is True
    bar.set_state("listening", NOW + 1.0)      # 新一轮：上一轮的时钟作废
    assert bar.heard_audio() is False
