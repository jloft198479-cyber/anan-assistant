"""设置窗：初值必须显示"正在运行的那份"。

踩过的坑（2026-10-24）：盘上 settings.json 里没存形象时，对话框按列表第一项
选中，而桌宠实际跑的是默认形象。老师打开设置直接点保存，形象被静默换掉。
所以初值只能来自调用方传进来的当前配置，不许对话框自己从盘上另推一套。
"""

from __future__ import annotations

from digital_human.config import Settings
from digital_human.settings_ui import SettingsDialog, _current_index


def test_current_index_picks_the_running_choice() -> None:
    """盘上没存、列表里有的值，都要能对上号。"""
    folders = ["anan", "hamster_red", "marmot_v2"]
    assert _current_index(folders, "marmot_v2") == 2
    assert _current_index(folders, "anan") == 0


def test_current_index_falls_back_to_first_when_unknown() -> None:
    """认不出的名字不能崩，退回第一项（组合框至少有个选中行）。"""
    folders = ["anan", "marmot_v2"]
    assert _current_index(folders, "") == 0
    assert _current_index(folders, "不存在的形象") == 0


def test_dialog_shows_the_settings_that_are_actually_running() -> None:
    """构造时收到的当前配置就是对话框的全部依据，存起来原样用。"""
    running = Settings(avatar="marmot_v2", tts_voice="longanyang", hotkey="rctrl")
    dialog = SettingsDialog(owner=0, on_save=lambda changes: None, current=running)
    assert dialog._current is running
    assert dialog._current.avatar == "marmot_v2"


def test_repainting_does_not_read_the_disk(tmp_path, monkeypatch) -> None:
    """读盘只许发生在开窗那一次；刷新文字、换形象都只认那份快照。

    拖音量、语速滑杆时每一动都要刷新旁边的数字，产品又是跟着 U 盘走的——
    这一动里读盘就是肉眼可见的卡顿。旧的那条测试只查"模块里没有
    read_settings"，可从 profile_for 照样能读到盘，所以它永远是绿的；
    这里改成让读盘直接抛。
    """
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    dialog = SettingsDialog(0, lambda changes: None, Settings(avatar="marmot_v2"))
    dialog.show()          # 开窗读一次快照，这次允许
    try:
        def boom(*args, **kwargs):
            raise AssertionError("刷新路径不该读盘")

        monkeypatch.setattr(config, "read_settings", boom)
        assert dialog._tuned()["voice"]     # 刷新取的就是它
        dialog._on_avatar_changed()         # 换形象也走同一份快照
        dialog._on_slider()                 # 拖滑杆时刷新文字，同样不读盘
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_saved_key_is_hidden_and_blank_keeps_it(tmp_path, monkeypatch) -> None:
    """设置窗在投影时会露在屏幕上：Key 不能明文摆出来；留空保存表示不改。"""
    from digital_human import config
    from digital_human.settings_ui import _text_of

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.save_api_key("sk-1234567890abcdef")
    monkeypatch.setattr(config, "_migrate_legacy_key", lambda: "sk-from-keyring-000")

    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(
        0, saved.append, Settings(api_key="sk-1234567890abcdef")
    )
    dialog.show()
    try:
        assert _text_of(dialog.ctrl_key) == ""
        dialog._save()
        # 留空＝不改：盘上那把 Key 原样保留，两条读路径都还认得它。
        assert saved
        assert saved[0]["api_key"] == "sk-1234567890abcdef"
        assert config.load_api_key() == "sk-1234567890abcdef"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_a_newly_typed_key_is_written_to_disk(tmp_path, monkeypatch) -> None:
    """填了新 Key 保存＝写进盘。老师填一次就该长期记住，不是每次开机再问一遍。"""
    from digital_human import config
    from digital_human.settings_ui import _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    key = "sk-" + "a" * 32
    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        _user32.SetWindowTextW(dialog.ctrl_key, key)
        dialog._save()
        assert config.read_settings()["provider_keys"]["dashscope"] == key
        assert config.build_settings().api_key == key    # 下次启动读到的就是它
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_clear_switch_removes_the_saved_key(tmp_path, monkeypatch) -> None:
    """Key 框留空＝不改，所以清除只能靠这个开关：填错了、换人接手都得能删干净。"""
    from digital_human import config
    from digital_human.settings_ui import _text_of

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    key = "sk-" + "b" * 32
    config.save_api_key(key)

    dialog = SettingsDialog(0, lambda changes: None, Settings(api_key=key))
    try:
        dialog.show()
        assert _text_of(dialog.ctrl_key) == ""      # 打开时本来就是空的
        dialog.clear_switch.checked = True
        dialog._save()
        assert "dashscope" not in config.read_settings()["provider_keys"]
        assert config.build_settings().api_key is None    # 下次启动别再自动恢复
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_platform_choice_is_saved_and_models_follow_it(tmp_path, monkeypatch) -> None:
    """脑子换一家：保存写回、型号选项按它取，语音那家不跟着遭殃。"""
    from digital_human import config
    from digital_human.models import EMBED, default_model, platforms
    from digital_human.settings_ui import CB_SETCURSEL, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    keys = {
        "dashscope": "sk-" + "c" * 32,
        "ark": "sk-" + "a" * 32,
    }
    config.write_settings(provider_keys=keys)

    dialog = SettingsDialog(
        0, lambda changes: None,
        Settings(brain_platform="dashscope", voice_platform="dashscope",
                 provider_keys=keys),
    )
    try:
        dialog.show()
        ids = [item.id for item in platforms()]
        _user32.SendMessageW(dialog.ctrl_platform, CB_SETCURSEL, ids.index("ark"), 0)
        dialog._on_brain_platform_changed()
        dialog._save()
        saved = config.read_settings()
        assert saved["brain_platform"] == "ark"
        assert saved["voice_platform"] == "dashscope"
        # 坐标那一格不跟着脑子走空：方舟没有这服务，仍指向真有的那家（D30/D31）
        assert dialog.model_combos[EMBED].value == default_model(EMBED, "dashscope")
        assert saved["embed_model"] == default_model(EMBED, "dashscope")
        assert saved["provider_keys"]["dashscope"] == keys["dashscope"]  # 别家的 Key 不陪葬
        settings = config.build_settings()
        assert settings.brain_platform == "ark"
        assert settings.voice_platform == "dashscope"
        assert settings.api_key == keys["ark"]
        assert settings.key_for("dashscope") == keys["dashscope"]
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_old_top_key_moves_into_slots_on_first_save(tmp_path, monkeypatch) -> None:
    """老存档只有顶层一把 Key：第一次保存要把它搬进平台槽，不能弄丢。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    config.write_settings(api_key="sk-old-000000000")

    dialog = SettingsDialog(0, lambda changes: None, config.build_settings())
    try:
        dialog.show()
        dialog._save()
        saved = config.read_settings()
        assert saved["provider_keys"]["dashscope"] == "sk-old-000000000"
        assert saved["api_key"] == ""
        assert config.build_settings().api_key == "sk-old-000000000"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_brain_and_voice_pages_are_self_contained() -> None:
    """对话页放平台+Key+答题/看图/按意思找型号；语音页放平台+Key+识别/合成型号。"""
    from digital_human.settings_ui import _user32

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        assert len(dialog._pages) == 4
        # 默认脑子、语音同一家：两页共用一把 Key，但语音页也能填。
        assert _user32.IsWindowEnabled(dialog.ctrl_voice_key)
        for name in ("ctrl_platform", "ctrl_key", "ctrl_llm_model",
                     "ctrl_vision_model", "ctrl_embed_model"):
            assert getattr(dialog, name) in dialog._pages[2], name
        for name in ("ctrl_voice_platform", "ctrl_voice_key",
                     "ctrl_asr_model", "ctrl_tts_model"):
            assert getattr(dialog, name) in dialog._pages[3], name

        dialog.set_page(2)
        assert _user32.IsWindowVisible(dialog.ctrl_platform)
        assert not _user32.IsWindowVisible(dialog.ctrl_voice_key)
        dialog.set_page(3)
        assert not _user32.IsWindowVisible(dialog.ctrl_platform)
        assert _user32.IsWindowVisible(dialog.ctrl_voice_key)
    finally:
        if dialog.alive:
            dialog.close()


def test_the_coordinate_row_is_filled_in_without_the_teacher_touching_it() -> None:
    """验收第 13 条：设置里有「按意思找」，已按所选平台自动填好，不用老师动手。

    特意用官方没有这服务的脑子（DeepSeek）＋一个没填的型号位：那一格也不许空着，
    要自动指向真有坐标服务的那家——脑子和坐标是两件事（D30/D31）。
    """
    from digital_human.models import EMBED, default_model, embed_platform
    from digital_human.settings_ui import _text_of, _user32

    running = Settings(
        brain_platform="deepseek", voice_platform="dashscope", embed_model="",
        provider_keys={"deepseek": "sk-d", "dashscope": "sk-a"},
    )
    dialog = SettingsDialog(0, lambda changes: None, running)
    try:
        dialog.show()
        host = embed_platform(running.brain_platform).id
        assert host == "dashscope"
        assert _user32.IsWindowEnabled(dialog.ctrl_embed_model)
        assert _text_of(dialog.ctrl_embed_model) == default_model(EMBED, host)
    finally:
        if dialog.alive:
            dialog.close()


def test_voice_page_key_is_editable_when_same_platform(tmp_path, monkeypatch) -> None:
    """同一家时语音页也能填 Key：在哪页填都行，存进同一格。"""
    from digital_human import config
    from digital_human.settings_ui import _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    key = "sk-" + "v" * 32

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        assert _user32.IsWindowEnabled(dialog.ctrl_voice_key)
        _user32.SetWindowTextW(dialog.ctrl_voice_key, key)
        dialog._save()
        assert config.read_settings()["provider_keys"]["dashscope"] == key
        assert config.build_settings().api_key == key
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_non_sk_key_is_accepted(tmp_path, monkeypatch) -> None:
    """方舟这类 Key 不以 sk- 开头，也不能被误判成“填错了”。"""
    from digital_human import config
    from digital_human.settings_ui import _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    key = "a" * 46

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        _user32.SetWindowTextW(dialog.ctrl_voice_key, key)
        dialog._save()
        assert config.read_settings()["provider_keys"]["dashscope"] == key
        assert config.build_settings().api_key == key
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_voice_platform_only_lists_voice_capable_platforms() -> None:
    """嘴和耳朵那张卡不列只会答题的平台，免得选完才发现不会说话。"""
    from digital_human.models import platform

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        assert platform("ark").name in dialog.platform_combo.items
        assert dialog.voice_platform_combo.items == [platform("dashscope").name]
    finally:
        if dialog.alive:
            dialog.close()


def test_voice_picker_follows_the_voice_platform() -> None:
    """音色清单属于"嘴"的平台：默认百炼就翻百炼那一套。"""
    dialog = SettingsDialog(0, lambda changes: None, Settings(voice_platform="dashscope"))
    try:
        dialog.show()
        assert len(dialog.voice_picker.voices) == 11
    finally:
        if dialog.alive:
            dialog.close()


def test_sound_switch_is_on_the_first_page_and_saves(tmp_path, monkeypatch) -> None:
    """状态音必须真的在「数字人」页上，勾掉保存后盘上就是关。

    它一直只有配置字段、没有控件；2026-10-31 晚从右键撤走之后，这里是唯一入口——
    所以不能只是"配置里有"，得界面上真能点到。
    """
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()

    dialog = SettingsDialog(0, lambda changes: None, Settings(sound=True))
    try:
        dialog.show()
        assert dialog.sound_switch.checked is True
        dialog.sound_switch.checked = False
        dialog._save()
        assert config.read_settings()["sound"] is False
        assert config.build_settings().sound is False
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_voice_selection_refreshes_the_hint(tmp_path, monkeypatch) -> None:
    """选音色、收起下拉都要把框下面那句说明刷新一遍。

    下拉的展开、滚动、绘制都由系统管，这里只关心"说明文字有没有跟着变"。
    """
    from ctypes import wintypes as wt

    from digital_human import config
    from digital_human.settings_ui import (
        CBN_CLOSEUP,
        CBN_SELCHANGE,
        ID_VOICE,
        WM_COMMAND,
        _user32,
    )

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    dialog = SettingsDialog(0, lambda changes: None, Settings())
    updates: list[int] = []
    try:
        dialog.show()
        combo = dialog.voice_picker
        monkeypatch.setattr(dialog, "_sync_voice_hint", lambda: updates.append(1))
        _user32.SendMessageW(
            dialog._hwnd, WM_COMMAND,
            wt.WPARAM((CBN_SELCHANGE << 16) | ID_VOICE), combo.hwnd,
        )
        assert len(updates) == 1                 # 改选立刻刷新
        _user32.SendMessageW(
            dialog._hwnd, WM_COMMAND,
            wt.WPARAM((CBN_CLOSEUP << 16) | ID_VOICE), combo.hwnd,
        )
        assert len(updates) == 2                 # 收起来再刷一次
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_volume_slider_starts_from_the_running_value(tmp_path, monkeypatch) -> None:
    """滑杆初值同样只认运行中的配置；拖到哪就存哪。"""
    from digital_human import config
    from digital_human.settings_ui import TBM_GETPOS, TBM_SETPOS, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(
        0, saved.append, Settings(avatar="marmot_v2", tts_volume=35)
    )
    try:
        dialog.show()
        assert int(_user32.SendMessageW(dialog.ctrl_volume, TBM_GETPOS, 0, 0)) == 35

        _user32.SendMessageW(dialog.ctrl_volume, TBM_SETPOS, 1, 80)
        dialog._save()
        assert saved and saved[0]["tts_volume"] == 80
        assert config.build_settings().tts_volume == 80
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_voice_combo_starts_at_the_running_voice_and_saves_the_pick(
    tmp_path, monkeypatch
) -> None:
    """音色下拉的初值只能是正在跑的那一个；选到谁就存谁。"""
    from digital_human import config
    from digital_human.models import VOICES

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(tts_voice=VOICES[3].id))
    try:
        dialog.show()
        assert dialog.voice_picker.selected_id == VOICES[3].id

        dialog.voice_picker.set_selected_id(VOICES[4].id)
        dialog._save()
        assert saved and saved[0]["tts_voice"] == VOICES[4].id
        assert config.build_settings().tts_voice == VOICES[4].id
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_second_dialog_closes_itself() -> None:
    """第二个设置窗点 X 必须能关掉。

    窗口类只注册一次，类上的消息过程如果绑死第一个实例，第二个窗的 WM_CLOSE
    会进第一个实例；它手里的句柄早已销毁，close() 变成空操作，窗口就关不掉了。
    第一个实例故意留着不删，让这条路由错误稳定复现，不靠内存复用碰运气。
    """
    from digital_human.settings_ui import WM_CLOSE, _user32

    running = Settings(avatar="marmot_v2", tts_voice="longanyang", hotkey="rctrl")
    first = SettingsDialog(owner=0, on_save=lambda changes: None, current=running)
    first.show()
    first.close()

    second = SettingsDialog(owner=0, on_save=lambda changes: None, current=running)
    second.show()
    try:
        _user32.SendMessageW(second._hwnd, WM_CLOSE, 0, 0)
        assert not second.alive
    finally:
        if second.alive:
            second.close()


def test_dialog_can_pick_a_brain_model(tmp_path, monkeypatch) -> None:
    """型号只能从预设里选；选谁存谁，地址不用填。"""
    from digital_human import config
    from digital_human.settings_ui import SettingsDialog

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None))
    try:
        dialog.show()
        combo = dialog.model_combos["llm"]
        assert combo.value == config.DEFAULT_MODEL

        combo.set_value("deepseek-v4-flash-0731")
        dialog._save()

        assert saved[0]["model"] == "deepseek-v4-flash-0731"
        assert config.read_settings()["model"] == "deepseek-v4-flash-0731"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_brain_model_shows_the_running_value() -> None:
    """和形象那条同一个道理：初值只能来自正在跑的那份配置。"""
    from digital_human.settings_ui import _text_of

    running = Settings(api_key=None, model="deepseek-v4-flash-0731")
    dialog = SettingsDialog(0, lambda changes: None, running)
    try:
        dialog.show()
        assert _text_of(dialog.ctrl_llm_model) == "deepseek-v4-flash-0731"
    finally:
        if dialog.alive:
            dialog.close()


def test_hotkey_box_records_the_key_you_press(tmp_path, monkeypatch) -> None:
    """没有下拉框：点一下录制框，按 F9，F9 就是新的按住说话键。"""
    from digital_human import config
    from digital_human.settings_ui import WM_KEYDOWN, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None, hotkey="rctrl"))
    try:
        dialog.show()
        dialog.hotkey_box.arm()
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYDOWN, 0x78, 0)

        assert dialog.hotkey_box.spec == (0x78, frozenset())
        assert dialog._hotkey_hint_kind == "ok"
        dialog._save()
        assert saved[0]["hotkey"] == "vk:0x78"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_right_ctrl_is_recorded_when_released(tmp_path, monkeypatch) -> None:
    """右 Ctrl 是默认键：按下再松开就该记成单键，不能要求再搭配别的键。"""
    from digital_human import config
    from digital_human.settings_ui import WM_KEYDOWN, WM_KEYUP, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None, hotkey="f9"))
    try:
        dialog.show()
        dialog.hotkey_box.arm()
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYDOWN, 0xA3, 0)
        assert dialog.hotkey_box.recording          # 还没松手，先不收
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYUP, 0xA3, 0)

        assert dialog.hotkey_box.spec == (0xA3, frozenset())
        dialog._save()
        assert saved[0]["hotkey"] == "vk:0xA3"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_ppt_conflicting_key_is_warned_not_blocked(tmp_path, monkeypatch) -> None:
    """按 B 会提示放映冲突，但老师坚持要用就得能存下来。"""
    from digital_human import config
    from digital_human.settings_ui import WM_KEYDOWN, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None, hotkey="rctrl"))
    try:
        dialog.show()
        dialog.hotkey_box.arm()
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYDOWN, 0x42, 0)

        assert dialog._hotkey_hint_kind == "warn"
        assert "黑屏" in dialog._hotkey_hint
        dialog._save()
        assert saved[0]["hotkey"] == "vk:0x42"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_escape_cancels_recording_without_changing_the_key(
    tmp_path, monkeypatch
) -> None:
    from digital_human import config
    from digital_human.settings_ui import WM_KEYDOWN, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None, hotkey="f9"))
    try:
        dialog.show()
        dialog.hotkey_box.arm()
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYDOWN, 0x1B, 0)

        assert not dialog.hotkey_box.recording
        assert dialog.hotkey_box.spec == (0x78, frozenset())
        dialog._save()
        assert saved[0]["hotkey"] == "vk:0x78"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_ime_swallowed_letter_is_read_from_the_physical_key(
    tmp_path, monkeypatch
) -> None:
    """中文输入法会把字母变成 VK_PROCESSKEY；消息里认不出键，就按物理键状态认。

    实机踩到的坑：录 B 存成了 vk:0xE5，按住说话直接失效。
    """
    from digital_human import config
    from digital_human.settings_ui import WM_KEYDOWN, _HotkeyBox, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=None, hotkey="rctrl"))
    pressed: set[int] = set()
    monkeypatch.setattr(_HotkeyBox, "_down", staticmethod(lambda vk: vk in pressed))
    monkeypatch.setattr(_HotkeyBox, "_mods_held", lambda self: frozenset())
    try:
        dialog.show()
        box = dialog.hotkey_box
        box.arm()
        _user32.SendMessageW(dialog.ctrl_hotkey, WM_KEYDOWN, 0xE5, 0)
        assert box.recording                    # 输入法吞掉的键不能算数

        pressed.add(0x42)
        box._poll()

        assert box.spec == (0x42, frozenset())
        assert dialog._hotkey_hint_kind == "warn"
        dialog._save()
        assert saved[0]["hotkey"] == "vk:0x42"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_right_ctrl_alone_is_captured_by_polling_too(tmp_path, monkeypatch) -> None:
    """右 Ctrl 单键两条路都要认：按下先挂起，松手才记成单键。"""
    from digital_human import config
    from digital_human.settings_ui import _HotkeyBox

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    dialog = SettingsDialog(0, lambda changes: None,
                            Settings(api_key=None, hotkey="f9"))
    pressed: set[int] = set()
    monkeypatch.setattr(_HotkeyBox, "_down", staticmethod(lambda vk: vk in pressed))
    try:
        dialog.show()
        box = dialog.hotkey_box
        box.arm()
        pressed.add(0xA3)
        box._poll()
        assert box.recording                     # 还按着，先不收

        pressed.clear()
        box._poll()
        assert box.spec == (0xA3, frozenset())
        assert not box.recording
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_switching_avatar_brings_its_voice_setup_but_leaves_answer_style(
    tmp_path, monkeypatch
) -> None:
    """换数字人＝音色、语速换成这个形象的出厂值；回答深度是老师的偏好，不动。"""
    from digital_human import config

    monkeypatch.setattr(config, "HOME_ENV", config.HOME_ENV)
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(
        0, saved.append, Settings(avatar="marmot_v2", tts_voice="longanyang")
    )
    try:
        dialog.show()
        # 先手调：换个音色、把深度回答开起来
        dialog.voice_picker.set_selected_id("longhua_v3")
        dialog.deep_switch.checked = True

        # 老师点了"安安"：音色、语速换成安安的出厂值
        target = [folder for folder, _name in dialog._avatars].index("anan")
        dialog.avatar_picker.select(target)

        assert dialog.voice_picker.selected_id == "longshanshan_v3"
        assert dialog.rate.value == 62          # 1.05 倍折进 0~100 的滑杆
        assert dialog.deep_switch.checked is True

        dialog._save()
        assert saved and saved[0]["tts_voice"] == "longshanshan_v3"
        assert saved[0]["speech_rate"] == 1.05
        assert saved[0]["answer_style"] == "deep"
        assert config.build_settings().speech_rate == 1.05
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_clicking_the_selected_avatar_card_keeps_the_hand_tuned_voice(
    tmp_path, monkeypatch
) -> None:
    """点已经选中那张卡只是在确认，不该把音色、语速、深度回答打回出厂值。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    dialog = SettingsDialog(
        0, lambda changes: None, Settings(avatar="marmot_v2", tts_voice="longanyang")
    )
    try:
        dialog.show()
        dialog.voice_picker.set_selected_id("longhua_v3")
        dialog.rate.value = 40                  # 0.96 倍，不是土拨鼠的 0.95
        dialog.deep_switch.checked = True

        dialog.avatar_picker.select(dialog.avatar_picker.selected)

        assert dialog.voice_picker.selected_id == "longhua_v3"
        assert dialog.rate.value == 40
        assert dialog.deep_switch.checked is True
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_a_legacy_mismatched_voice_shows_the_avatars_own_set(
    tmp_path, monkeypatch
) -> None:
    """盘上还留着旧版的全局音色时，打开设置就该看到土拨鼠自己那套。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.write_settings(avatar="marmot_v2", voice="longshanshan_v3", speech_rate=1.0)
    running = config.build_settings()
    dialog = SettingsDialog(0, lambda changes: None, running)
    try:
        dialog.show()
        assert dialog.voice_picker.selected_id == "longlaobo_v3"
        assert dialog.rate.value == 38          # 0.95 倍
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_each_avatar_remembers_its_own_tuned_voice(tmp_path, monkeypatch) -> None:
    """换到别人是别人的那套，换回来还是自己调过的那套，不会串。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.write_settings(
        avatar="marmot_v2",
        voice_sets={"marmot_v2": {"voice": "longhua_v3", "rate": 1.1}},
    )
    dialog = SettingsDialog(0, lambda changes: None, config.build_settings())
    try:
        dialog.show()
        assert dialog.voice_picker.selected_id == "longhua_v3"

        def click(folder: str) -> None:
            index = [name for name, _label in dialog._avatars].index(folder)
            dialog.avatar_picker.select(index)

        click("anan")
        assert dialog.voice_picker.selected_id == "longshanshan_v3"
        assert dialog.rate.value == 62
        click("marmot_v2")
        assert dialog.voice_picker.selected_id == "longhua_v3"
        assert dialog.rate.value == 75          # 1.1 倍
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_rate_and_style_are_saved_and_read_back(tmp_path, monkeypatch) -> None:
    """语速滑杆、深度回答开关：存得进、读得回。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings())
    try:
        dialog.show()
        dialog.rate.value = 75                  # 折回 1.1 倍
        dialog.deep_switch.checked = True
        dialog._save()
        assert saved and saved[0]["speech_rate"] == 1.1
        assert saved[0]["answer_style"] == "deep"
        built = config.build_settings()
        assert built.speech_rate == 1.1
        assert built.answer_style == "deep"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_strict_mode_is_saved_and_read_back(tmp_path, monkeypatch) -> None:
    """严格模式开关：设置窗存得进，build_settings 读得回（改前它只认命令行）。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings())
    try:
        dialog.show()
        assert dialog.strict_switch.checked is False
        dialog.strict_switch.checked = True
        dialog._save()
        assert saved and saved[0]["strict_grounding"] is True
        built = config.build_settings()
        assert built.strict_grounding is True
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_two_pages_list_all_four_kinds_and_start_from_the_running_choice() -> None:
    """对话/语音两页的四行只能从清单里长出来；初值仍是正在跑的那一份。"""
    from digital_human.models import ASR, LLM, TTS, VISION, options

    running = Settings(
        model="deepseek-v4-flash-0731",
        vision_model="qwen3-vl-plus",
        asr_model="fun-asr-realtime",
        tts_model="cosyvoice-v3-flash",
    )
    dialog = SettingsDialog(0, lambda changes: None, running)
    try:
        dialog.show()
        for kind in (LLM, VISION, ASR, TTS):
            assert dialog.model_combos[kind].items == [o.id for o in options(kind)]
        assert dialog.model_combos[LLM].value == "deepseek-v4-flash-0731"
        assert dialog.model_combos[VISION].value == "qwen3-vl-plus"
    finally:
        if dialog.alive:
            dialog.close()


def test_model_page_saves_each_kind_independently(tmp_path, monkeypatch) -> None:
    """四类各存各的：换了看图模型，对话模型不会被带走。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(model="deepseek-v4-flash-0731"))
    try:
        dialog.show()
        dialog.model_combos["vision"].set_value("qwen3-vl-plus")
        dialog.model_combos["asr"].set_value("paraformer-realtime-v2")
        dialog.model_combos["tts"].set_value("cosyvoice-v3-flash")
        dialog._save()

        assert saved[0]["model"] == "deepseek-v4-flash-0731"
        assert saved[0]["vision_model"] == "qwen3-vl-plus"
        assert saved[0]["asr_model"] == "paraformer-realtime-v2"
        assert saved[0]["tts_model"] == "cosyvoice-v3-flash"
        built = config.build_settings()
        assert built.vision_model == "qwen3-vl-plus"
        assert built.asr_model == "paraformer-realtime-v2"
        assert built.tts_model == "cosyvoice-v3-flash"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_avatar_list_selects_a_row_and_ignores_out_of_range(
    tmp_path, monkeypatch
) -> None:
    """形象列表：选中一行就换形象；没有的那一行不接。

    列表是系统控件，行数就等于形象数——不再有"预留一格"这种自绘时代的规矩。
    """
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        picker = dialog.avatar_picker
        assert len(picker.items) == len(dialog._avatars)
        assert picker.selected_id in [folder for folder, _ in dialog._avatars]

        other = 0 if picker.selected_id != dialog._avatars[0][0] else 1
        picker.select(other)
        assert picker.selected_id == dialog._avatars[other][0]
        picker.select(len(picker.items))     # 越界：忽略，不崩
        assert picker.selected_id == dialog._avatars[other][0]
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_persona_box_starts_from_the_running_value_and_saves_it(
    tmp_path, monkeypatch
) -> None:
    """人设框的初值只认正在跑的那一份；保存时按形象记在它自己名下。"""
    from digital_human import config
    from digital_human.settings_ui import _text_of, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(
        0, saved.append, Settings(avatar="marmot_v2", persona="幽默风趣，爱打比方")
    )
    try:
        dialog.show()
        assert _text_of(dialog.ctrl_persona) == "幽默风趣，爱打比方"

        _user32.SetWindowTextW(dialog.ctrl_persona, "调皮可爱，爱开玩笑")
        dialog._save()
        assert saved[0]["persona"] == "调皮可爱，爱开玩笑"
        assert config.build_settings().persona == "调皮可爱，爱开玩笑"
        assert config.profile_for("anan")["persona"] == ""   # 别人的那格不被带走
        # 旧的两本账被清空，以后只有 avatar_profiles 这一个真相
        on_disk = config.read_settings()
        assert on_disk["avatar_profiles"]["marmot_v2"]["persona"] == "调皮可爱，爱开玩笑"
        assert on_disk["voice_sets"] == {}
        assert on_disk["persona_sets"] == {}
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_switching_avatar_swaps_the_persona_and_blank_clears_it(
    tmp_path, monkeypatch
) -> None:
    """换形象时人设跟着换；清空再保存＝这个形象回到"未设人设"。"""
    from digital_human import config
    from digital_human.settings_ui import _text_of, _user32

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.write_settings(
        avatar="marmot_v2",
        persona_sets={"marmot_v2": "说话干脆，先给结论", "anan": "活泼，爱夸人"},
    )
    dialog = SettingsDialog(0, lambda changes: None, config.build_settings())
    try:
        dialog.show()
        assert _text_of(dialog.ctrl_persona) == "说话干脆，先给结论"

        def click(folder: str) -> None:
            index = [name for name, _label in dialog._avatars].index(folder)
            dialog.avatar_picker.select(index)

        click("anan")
        assert _text_of(dialog.ctrl_persona) == "活泼，爱夸人"
        click("marmot_v2")
        assert _text_of(dialog.ctrl_persona) == "说话干脆，先给结论"

        click("anan")
        _user32.SetWindowTextW(dialog.ctrl_persona, "")
        dialog._save()
        assert config.profile_for("anan")["persona"] == ""
        assert config.profile_for("marmot_v2")["persona"] == "说话干脆，先给结论"
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_tab_from_a_model_dropdown_reaches_the_next_control() -> None:
    """型号下拉是只读下拉；Tab 不能从第一个模型跳回页签，要落到下一个控件。"""
    from digital_human.settings_ui import (
        VK_TAB,
        WM_KEYDOWN,
        SettingsDialog,
        _user32,
    )

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        dialog.set_page(2)
        first = dialog.model_combos["llm"]
        _user32.SetFocus(first.hwnd)
        assert int(_user32.GetFocus()) == first.hwnd

        _user32.SendMessageW(first.hwnd, WM_KEYDOWN, VK_TAB, 0)
        follow = int(_user32.GetFocus())
        assert follow != dialog.tabs
        assert (follow == dialog.model_combos["vision"].hwnd
                or int(_user32.GetParent(follow) or 0)
                == dialog.model_combos["vision"].hwnd)
    finally:
        if dialog.alive:
            dialog.close()


def test_selecting_a_model_refreshes_its_description() -> None:
    """换一个预设型号，下面那行说明要跟着变，不能还写着上一个模型的介绍。"""
    from digital_human.settings_ui import (
        CBN_SELCHANGE,
        ID_LLM_MODEL,
        WM_COMMAND,
        SettingsDialog,
        _text_of,
        _user32,
    )

    dialog = SettingsDialog(0, lambda changes: None, Settings())
    try:
        dialog.show()
        dialog.set_page(2)
        combo = dialog.model_combos["llm"]
        before = _text_of(dialog._model_desc["llm"])

        combo.set_value(combo.items[-1])
        _user32.SendMessageW(
            dialog._hwnd, WM_COMMAND,
            (CBN_SELCHANGE << 16) | ID_LLM_MODEL, combo.hwnd,
        )
        assert _text_of(dialog._model_desc["llm"]) != before
    finally:
        if dialog.alive:
            dialog.close()


def test_clearing_the_key_disables_the_box_and_tab_still_moves(
    tmp_path, monkeypatch
) -> None:
    """勾"清除 Key"要走真实点击的路径：框置灰、提示换口径、Tab 还能继续走。

    踩过的坑（2026-10-30）：置灰只是画面上灰了，控件仍留在焦点表里；
    Tab 从"接口地址"算到这一格，SetFocus 对灰框不生效，焦点原地不动，
    键盘用户勾了清除就只能拿鼠标点保存。
    """
    from digital_human import config
    from digital_human.settings_ui import (
        BM_SETCHECK,
        BN_CLICKED,
        BST_CHECKED,
        ID_CLEAR_KEY,
        VK_TAB,
        WM_COMMAND,
        WM_KEYDOWN,
        _text_of,
        _user32,
    )

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    config.data_dir.cache_clear()
    old = "sk-" + "c" * 32
    config.save_api_key(old)

    saved: list[dict[str, object]] = []
    dialog = SettingsDialog(0, saved.append, Settings(api_key=old))
    try:
        dialog.show()
        dialog.set_page(2)
        # 真的点一下勾选框：BM_SETCHECK + BN_CLICKED，和鼠标走同一条路。
        _user32.SendMessageW(dialog.clear_switch.hwnd, BM_SETCHECK, BST_CHECKED, 0)
        _user32.SendMessageW(
            dialog._hwnd, WM_COMMAND,
            (BN_CLICKED << 16) | ID_CLEAR_KEY, dialog.clear_switch.hwnd,
        )
        assert not _user32.IsWindowEnabled(dialog.ctrl_key)
        assert "勾上清除" in _text_of(dialog._key_hint)

        # 从平台下拉按 Tab 要能跳过置灰的 Key 框，落到勾选框，不能卡在原地。
        _user32.SetFocus(dialog.ctrl_platform)
        _user32.SendMessageW(dialog.ctrl_platform, WM_KEYDOWN, VK_TAB, 0)
        assert int(_user32.GetFocus()) == dialog.clear_switch.hwnd

        # Shift+Tab 从勾选框要能回到平台下拉，同样跳过灰框。
        dialog.focus_next(dialog.clear_switch.hwnd, backwards=True)
        assert int(_user32.GetFocus()) == dialog.ctrl_platform

        # 灰框里就算还留着字，保存也以清除为准。
        _user32.SetWindowTextW(dialog.ctrl_key, "sk-" + "d" * 32)
        dialog._save()
        assert saved[0]["api_key"] is None
        assert "dashscope" not in config.read_settings()["provider_keys"]
        assert config.build_settings().api_key is None
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()


def test_importing_a_pack_refreshes_the_list_and_selects_it(tmp_path, monkeypatch) -> None:
    """导入成功这一下，用户要立刻看见两件事：列表里多了一行、并且已经选中它。"""
    import json

    from PIL import Image

    from digital_human import config, ui

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    src = tmp_path / "src"
    (src / "frames").mkdir(parents=True)
    Image.new("RGBA", (100, 150), (200, 80, 40, 255)).save(src / "frames" / "idle-0.png")
    (src / "avatar.json").write_text(
        json.dumps({"name": "小熊", "canvas": [200, 300],
                    "states": {"idle": ["idle-0.png"]}}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(ui, "pick_folder", lambda hwnd, title: str(src))
    monkeypatch.setattr(ui, "message_box", lambda *args, **kwargs: True)

    dialog = SettingsDialog(0, lambda changes: None, Settings(avatar="marmot_v2"))
    dialog.show()
    try:
        dialog._import_avatar()
        assert dialog.avatar_picker.selected_id == "小熊"
        assert ("小熊", "★ 小熊") in dialog._avatars
        assert (tmp_path / "characters" / "小熊" / "avatar.json").is_file()
    finally:
        if dialog.alive:
            dialog.close()
        config.data_dir.cache_clear()
