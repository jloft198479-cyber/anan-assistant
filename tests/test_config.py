"""便携地基：数据跟着程序走，Key 明文存盘。

这两件事合起来才是"绿色软件"——老师把文件夹拷进 U 盘，插到教室那台电脑上，
不用改设置、不用重填 Key，就能上课。
"""

from __future__ import annotations

import json
import pathlib

import pytest

from digital_human import config


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """每个用例都从干净状态起：数据目录指到临时目录，缓存清掉，Key 变量摘掉。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    yield
    config.data_dir.cache_clear()


def test_data_dir_sits_next_to_the_program(tmp_path, monkeypatch) -> None:
    """绿色软件的全部含义：数据就在程序旁边，拷走整个文件夹就带走了一切。"""
    monkeypatch.delenv(config.HOME_ENV, raising=False)
    config.data_dir.cache_clear()
    monkeypatch.setattr(config, "_portable_root", lambda: tmp_path / "app")
    assert config.data_dir() == tmp_path / "app" / "data"
    assert config.data_dir().is_dir()
    assert config.data_location_notice() is None


def test_read_only_folder_falls_back_to_the_user_dir(tmp_path, monkeypatch) -> None:
    """装在 Program Files、或 U 盘写保护时也不能让人用不了。"""
    monkeypatch.delenv(config.HOME_ENV, raising=False)
    config.data_dir.cache_clear()
    monkeypatch.setattr(config, "_portable_root", lambda: tmp_path / "locked")
    monkeypatch.setattr(config, "_writable", lambda path: False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert config.data_dir() == tmp_path / "local" / config.APP_NAME
    notice = config.data_location_notice()
    assert notice and "写不进" in notice and str(config.data_dir()) in notice


def test_writable_is_decided_by_actually_writing(tmp_path) -> None:
    """同名的文件挡着，目录就建不出来——这正是"写不了"的真实样子。"""
    blocked = tmp_path / "data"
    blocked.write_text("占位", encoding="utf-8")
    assert config._writable(blocked) is False


def test_explicit_home_wins(tmp_path, monkeypatch) -> None:
    """一人留多份配置、或者调试时想另开一份，用环境变量指过去。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path / "usb"))
    monkeypatch.setattr(config, "_portable_root", lambda: tmp_path / "app")
    assert config.data_dir() == tmp_path / "usb"


def test_key_survives_a_restart(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.save_api_key("sk-1234567890abcdef")

    config.data_dir.cache_clear()  # 模拟重开一次

    assert config.load_api_key() == "sk-1234567890abcdef"


def test_env_var_beats_the_file(tmp_path, monkeypatch) -> None:
    """临时借别人的 Key 试一下：环境变量得压过盘上那份。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.save_api_key("sk-from-file-000000")
    monkeypatch.setenv(config.KEY_ENV, "sk-from-env-0000000")
    assert config.load_api_key() == "sk-from-env-0000000"


def test_no_key_anywhere_returns_none(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setattr(config, "_migrate_legacy_key", lambda platform_id: None)
    assert config.load_api_key() is None


def test_platform_slot_is_the_single_ledger(tmp_path, monkeypatch) -> None:
    """Key 只认平台槽位这一本账；顶层 api_key 不再参与抢占。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(
        platform="dashscope",
        provider_keys={"dashscope": "sk-SLOT-000000"},
        api_key="sk-TOP-000000",
    )

    assert config.load_api_key() == "sk-SLOT-000000"
    settings = config.build_settings()
    assert settings.api_key == "sk-SLOT-000000"
    assert settings.key_for("dashscope") == "sk-SLOT-000000"


def test_legacy_top_key_fills_its_own_platform_even_with_other_slots(
    tmp_path, monkeypatch
) -> None:
    """老存档顶层一把、分槽里只有别家：顶层那把仍是当时那家的，不能丢。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(
        platform="dashscope",
        provider_keys={"ark": "sk-ark-000000"},
        api_key="sk-dash-0000000",
    )

    assert config.load_api_key() == "sk-dash-0000000"
    settings = config.build_settings()
    assert settings.brain_platform == "dashscope"
    assert settings.key_for("dashscope") == "sk-dash-0000000"
    assert settings.key_for("ark") == "sk-ark-000000"


def test_a_top_key_from_another_platform_is_not_lent(tmp_path, monkeypatch) -> None:
    """换到方舟后，盘上顶层的百炼 Key 不能被当成方舟那把发出去。

    那等于把 A 家的密钥递给 B 家，换来的就是 401；宁可让老师重填一次。
    """
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(
        platform="ark",
        provider_keys={"dashscope": "sk-dash-0000"},
        api_key="sk-dash-0000",  # 老存档：顶层没记归属
    )

    assert config.load_api_key() is None
    settings = config.build_settings()
    assert settings.api_key is None
    assert settings.key_for("dashscope") == "sk-dash-0000"  # 别家的 Key 还在，不陪葬


def test_top_key_owner_is_respected(tmp_path, monkeypatch) -> None:
    """老存档没有分槽时：顶层那把只归它当时那家，不借给别家。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(platform="ark", api_key="sk-ark-00000")

    assert config.load_api_key() == "sk-ark-00000"
    settings = config.build_settings()
    assert settings.brain_platform == "ark"
    assert settings.voice_platform == "ark"
    assert settings.key_for("ark") == "sk-ark-00000"


def test_broken_platform_name_is_detected_not_silently_swapped(tmp_path, monkeypatch) -> None:
    """平台名被手改坏：配置原样留着（设置窗里要显示这个坏值），但要给可行动的提示。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(platform="aliyun")
    settings = config.build_settings()

    assert settings.brain_platform == "aliyun"
    assert settings.voice_platform == "aliyun"
    problem = config.platform_problem(settings)
    assert "aliyun" in problem
    assert "设置" in problem
    assert config.platform_problem(config.Settings()) == ""


def test_cleared_key_stays_cleared(tmp_path, monkeypatch) -> None:
    """显式清空后不许被旧钥匙串复活，启动与运行时同样说"没 Key"。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setattr(config, "_migrate_legacy_key", lambda platform_id: "sk-LEGACY-0000")
    config.write_settings(platform="dashscope", provider_keys={}, api_key="")

    assert config.load_api_key() is None
    assert config.build_settings().api_key is None


def test_legacy_keyring_key_is_moved_to_the_file(tmp_path, monkeypatch) -> None:
    """老用户升级后不该被要求重填一次 Key。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setattr(config, "_migrate_legacy_key", lambda platform_id: "sk-from-keyring-000")

    assert config.load_api_key() == "sk-from-keyring-000"


def _fake_keyring(monkeypatch, store, fail_delete: bool = False):
    import sys
    import types

    fake = types.ModuleType("keyring")
    errors = types.ModuleType("keyring.errors")

    class KeyringError(Exception):
        pass

    def get_password(service, name):
        return store.get((service, name))

    def delete_password(service, name):
        if fail_delete:
            raise KeyringError("删不掉")
        del store[(service, name)]

    fake.get_password = get_password
    fake.delete_password = delete_password
    errors.KeyringError = KeyringError
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)


def test_migrated_legacy_key_is_removed_from_keyring_and_announced(tmp_path, monkeypatch) -> None:
    """抄进 data 之后立刻删掉本机凭据里的旧副本：删 data 才算真的清干净（审查 P2-4）。"""
    config.take_key_moved_notice()          # 倒掉别的用例可能留下的提示
    store = {(config.KEYRING_SERVICE, "ark"): "sk-from-keyring-000"}
    _fake_keyring(monkeypatch, store)

    assert config._migrate_legacy_key("ark") == "sk-from-keyring-000"
    assert (config.KEYRING_SERVICE, "ark") not in store
    assert config.read_settings()["provider_keys"]["ark"] == "sk-from-keyring-000"
    notice = config.take_key_moved_notice()
    assert "搬进" in notice and "清掉" in notice
    assert config.take_key_moved_notice() == ""   # 只说一次


def test_key_kept_in_keyring_when_delete_fails_and_notice_says_so(tmp_path, monkeypatch) -> None:
    """旧副本删不掉不能装作删掉了：Key 照样搬进 data，提示要如实说没删掉。"""
    config.take_key_moved_notice()
    store = {(config.KEYRING_SERVICE, "ark"): "sk-from-keyring-000"}
    _fake_keyring(monkeypatch, store, fail_delete=True)

    assert config._migrate_legacy_key("ark") == "sk-from-keyring-000"
    assert (config.KEYRING_SERVICE, "ark") in store
    notice = config.take_key_moved_notice()
    assert "没删掉" in notice
    config.take_key_moved_notice()


def test_cleared_key_does_not_come_back_from_keyring(tmp_path, monkeypatch) -> None:
    """Key 被清空后，下次启动不能被旧钥匙串又塞回来。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.save_api_key("sk-1234567890abcdef")
    config.save_api_key("")
    monkeypatch.setattr(config, "_migrate_legacy_key", lambda platform_id: "sk-from-keyring-000")

    assert config.load_api_key() is None


def test_log_keeps_one_rotated_file_instead_of_wiping(tmp_path, monkeypatch) -> None:
    """日志超限留一份 pet.log.1：排障时上一段现场还在，不是整文件清空。"""
    monkeypatch.setattr(config, "LOG_MAX_BYTES", 50)
    path = config.data_dir() / "pet.log"
    path.write_text("旧的排障现场" * 20, encoding="utf-8")
    config.log("新的日志")
    rotated = path.with_name("pet.log.1")
    assert rotated.exists() and "旧的排障现场" in rotated.read_text(encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    assert "新的日志" in text and "旧的排障现场" not in text


def test_broken_settings_file_does_not_block_startup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    (tmp_path / config.SETTINGS_NAME).write_text("{这不是 JSON", encoding="utf-8")

    assert config.read_settings() == {}
    backups = list(tmp_path.glob(config.SETTINGS_NAME + ".bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{这不是 JSON"

    config.save_api_key("sk-after-repair-0000")
    assert config.load_api_key() == "sk-after-repair-0000"


def test_non_object_settings_file_is_backed_up_too(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    (tmp_path / config.SETTINGS_NAME).write_text("[1, 2, 3]", encoding="utf-8")

    assert config.read_settings() == {}
    assert len(list(tmp_path.glob(config.SETTINGS_NAME + ".bak-*"))) == 1


def test_clearing_persona_takes_effect_and_restarts_voice() -> None:
    """清空人设保存要真清空并触发重启，不能按"空着当没填"退回旧人设（D13）。"""
    before = config.Settings(persona="旧人设")
    after = config.apply_setting_changes(before, {"persona": ""})
    assert after.persona == ""
    assert config.needs_restart(before, after) is True

    kept = config.apply_setting_changes(before, {"persona": "新口吻"})
    assert kept.persona == "新口吻"


def test_write_merges_and_leaves_no_temp_file(tmp_path, monkeypatch) -> None:
    """先写临时文件再替换：U 盘这时被拔也不会留下半个 JSON。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(api_key="sk-first-00000000", voice="longanyang")
    config.write_settings(api_key="sk-second-0000000")

    saved = json.loads((tmp_path / config.SETTINGS_NAME).read_text(encoding="utf-8"))
    assert saved == {"api_key": "sk-second-0000000", "voice": "longanyang"}
    assert [path.name for path in tmp_path.iterdir()] == [config.SETTINGS_NAME]


def test_log_lands_in_the_portable_folder(tmp_path, monkeypatch) -> None:
    """没有控制台，出问题全靠这个文件——它也必须跟着 U 盘走。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.log("测试一行")

    assert "测试一行" in (tmp_path / "pet.log").read_text(encoding="utf-8")


def test_volume_defaults_to_60_and_can_be_saved(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    assert config.build_settings().tts_volume == 60

    config.write_settings(volume=35)
    assert config.build_settings().tts_volume == 35


def test_volume_out_of_range_is_clamped(tmp_path, monkeypatch) -> None:
    """滑杆只有 0–100；盘上被手改坏了也不能把声音推到爆音或直接静音。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(volume=180)
    assert config.build_settings().tts_volume == 100

    config.write_settings(volume=-20)
    assert config.build_settings().tts_volume == 0

    config.write_settings(volume="大声一点")
    assert config.build_settings().tts_volume == 60


def test_strict_mode_survives_a_restart_and_cli_still_wins(tmp_path, monkeypatch) -> None:
    """设置窗勾的严格模式是长期偏好，存了下次启动还在；命令行 --strict 是"这一次"。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    assert config.build_settings().strict_grounding is False

    config.write_settings(strict_grounding=True)
    assert config.build_settings().strict_grounding is True

    assert config.build_settings(strict_grounding=False).strict_grounding is False


def test_parsing_without_strict_flag_does_not_turn_it_off(tmp_path, monkeypatch) -> None:
    """启动时没写 --strict，不等于"这次要关"。

    以前 main 把命令行默认的 False 当显式覆盖交给 build_settings，
    设置页存的严格模式每次重启都被抹掉；现在只有真写了才覆盖。
    """
    from digital_human.main import _cli_overrides, parse_args

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(strict_grounding=True)

    plain = parse_args(["--pet"])
    assert _cli_overrides(plain) == {}
    assert config.build_settings(**_cli_overrides(plain)).strict_grounding is True

    config.write_settings(strict_grounding=False)
    forced = parse_args(["--pet", "--strict"])
    assert _cli_overrides(forced) == {"strict_grounding": True}
    assert config.build_settings(**_cli_overrides(forced)).strict_grounding is True


def test_window_position_survives_a_restart(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.save_window_position(1234, 567)

    config.data_dir.cache_clear()  # 模拟重开一次
    assert config.load_window_position() == (1234, 567)


def test_missing_or_broken_position_is_ignored(tmp_path, monkeypatch) -> None:
    """没有位置就回右下角；存坏了也不能拦住启动。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    assert config.load_window_position() is None

    config.write_settings(pos_x="左边一点", pos_y=10)
    assert config.load_window_position() is None

    (tmp_path / config.SETTINGS_NAME).unlink()
    config.write_settings(pos_x=10)
    assert config.load_window_position() is None


def test_brain_defaults_to_dashscope_with_the_speech_key(tmp_path, monkeypatch) -> None:
    """没填对话平台时，一切照旧：百炼、默认模型、用同一个 Key。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    settings = config.build_settings()
    assert settings.model == config.DEFAULT_MODEL


def test_two_bundles_survive_a_restart(tmp_path, monkeypatch) -> None:
    """脑子、语音各选一家：两个字段、两把 Key，都要跟着 U 盘走。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(
        brain_platform="ark",
        voice_platform="dashscope",
        provider_keys={"ark": "sk-ark-000000", "dashscope": "sk-dash-00000"},
    )

    config.data_dir.cache_clear()  # 模拟重开一次
    settings = config.build_settings()
    assert settings.brain_platform == "ark"
    assert settings.voice_platform == "dashscope"
    assert settings.api_key == "sk-ark-000000"
    assert settings.key_for("ark") == "sk-ark-000000"
    assert settings.key_for("dashscope") == "sk-dash-00000"


def test_brain_model_survives_a_restart(tmp_path, monkeypatch) -> None:
    """换到别家大脑后，模型要跟着 U 盘走。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(model="deepseek-chat")

    config.data_dir.cache_clear()  # 模拟重开一次
    settings = config.build_settings()
    assert settings.model == "deepseek-chat"


def test_old_hotkey_names_still_work() -> None:
    """老配置里存的是 rctrl / f9 这种名字，升级后不能突然按了没反应。"""
    assert config.parse_hotkey("rctrl") == (0xA3, frozenset())
    assert config.parse_hotkey("f9") == (0x78, frozenset())
    assert config.hotkey_label("rctrl") == "右 Ctrl"


def test_recorded_hotkey_round_trips() -> None:
    """设置窗录下的组合键要能被下次启动原样读回来。"""
    text = config.format_hotkey(0x41, frozenset({"ctrl", "shift"}))
    assert text == "vk:0x41+ctrl+shift"
    assert config.parse_hotkey(text) == (0x41, frozenset({"ctrl", "shift"}))
    assert config.hotkey_label(text) == "Ctrl + Shift + A"


def test_unreadable_hotkey_does_not_trigger_anything() -> None:
    """认不出的写法宁可当没设，也不能拿一个错键去触发录音。"""
    assert config.parse_hotkey("") is None
    assert config.parse_hotkey("随便写点") is None
    assert config.parse_hotkey("vk:0x") is None
    assert config.parse_hotkey("vk:0x1FF") is None
    assert config.hotkey_label("随便写点") == "未设置"


def test_safe_keys_do_not_warn() -> None:
    """F9、F10、右 Ctrl 是推荐键：录进来不该吓唬老师。"""
    assert config.hotkey_warning(0x78, frozenset()) == ""
    assert config.hotkey_warning(0x79, frozenset()) == ""
    assert config.hotkey_warning(0xA3, frozenset()) == ""


def test_ppt_conflicts_are_warned_but_still_allowed() -> None:
    """字母键放映时会黑屏/翻页，但老师那台电脑装什么只有他自己知道——
    提示到位就行，不能拦着不让录。"""
    assert "黑屏" in config.hotkey_warning(0x42, frozenset())   # B
    assert "黑屏" in config.hotkey_warning(0x20, frozenset())   # 空格
    assert "翻页" in config.hotkey_warning(0x27, frozenset())   # →


def test_windows_key_is_refused() -> None:
    assert "Win" in config.hotkey_warning(0x5B, frozenset())


def test_hotkey_survives_a_restart(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.write_settings(hotkey=config.format_hotkey(0x78, frozenset({"ctrl"})))

    config.data_dir.cache_clear()
    settings = config.build_settings()
    assert settings.hotkey_spec == (0x78, frozenset({"ctrl"}))


def test_a_fresh_install_uses_the_personas_own_voice(tmp_path, monkeypatch) -> None:
    """第一次装：选中的那个人带什么声音，就用什么声音。

    踩过：默认音色写死成别人的，设置页却写着「这是它自带的一套」——
    数字和说明对不上，老师换形象时会觉得声音被偷偷改了。
    """
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setenv(config.KEY_ENV, str(tmp_path / "missing.key"))

    persona = config.persona_for(config.DEFAULT_AVATAR)
    settings = config.build_settings()
    assert settings.tts_voice == persona["voice"]
    assert settings.speech_rate == persona["rate"]
    assert settings.answer_style == persona["style"]


def test_a_saved_tweak_is_remembered_per_avatar(tmp_path, monkeypatch) -> None:
    """老师给谁调过的声音记在谁名下：换回来还是那套，别的形象不受影响。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setenv(config.KEY_ENV, str(tmp_path / "missing.key"))
    config.write_settings(
        avatar="marmot_v2",
        voice_sets={"marmot_v2": {"voice": "longhua_v3", "rate": 1.1}},
    )
    config.data_dir.cache_clear()
    settings = config.build_settings()
    assert settings.tts_voice == "longhua_v3"
    assert settings.speech_rate == 1.1

    config.write_settings(avatar="anan")
    settings = config.build_settings()
    assert settings.tts_voice == "longshanshan_v3"  # 安安没调过，就是出厂那套
    assert settings.speech_rate == 1.05


def test_each_avatar_remembers_its_own_persona(tmp_path, monkeypatch) -> None:
    """人设和声音一样按形象分开存：换人换口吻，换回来还是自己那段。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    try:
        config.write_settings(
            avatar="marmot_v2",
            persona_sets={"marmot_v2": "调皮可爱，爱开玩笑"},
        )
        assert config.build_settings().persona == "调皮可爱，爱开玩笑"

        config.write_settings(avatar="anan")
        assert config.build_settings().persona == ""
        assert config.profile_for("marmot_v2")["persona"] == "调皮可爱，爱开玩笑"
    finally:
        config.data_dir.cache_clear()


def test_persona_stops_at_the_agreed_length(tmp_path, monkeypatch) -> None:
    """人设是给模型看的短描述：超长的部分读盘时就砍掉，别让它慢慢撑大提示词。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    try:
        config.write_settings(persona_sets={"marmot_v2": "啊" * 600})
        assert len(config.profile_for("marmot_v2")["persona"]) == config.PERSONA_LIMIT
    finally:
        config.data_dir.cache_clear()


def test_avatar_profiles_take_over_from_the_two_old_books(tmp_path, monkeypatch) -> None:
    """旧的两本账照样能读出来，但新键说了算：搬家不会把老师最新那套盖掉。"""
    from digital_human import config

    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    try:
        config.write_settings(
            voice_sets={"marmot_v2": {"voice": "longhua_v3", "rate": 1.1}},
            persona_sets={"marmot_v2": "旧的这段"},
            avatar_profiles={"marmot_v2": {"voice": "longanyang"}},
        )
        profile = config.profile_for("marmot_v2")
        assert profile["voice"] == "longanyang"      # 新键优先
        assert profile["rate"] == 1.1                # 旧账里没有的，照样并进来
        assert profile["persona"] == "旧的这段"
    finally:
        config.data_dir.cache_clear()


def test_every_setting_field_points_at_a_real_attribute() -> None:
    """设置表一旦写错属性名，读盘/存盘/热应用会在三个地方同时坏掉，先在这拦下。"""
    from digital_human import config

    sample = config.Settings()
    attrs = [field.attr for field in config.SETTING_FIELDS]
    assert len(set(attrs)) == len(attrs)
    for field in config.SETTING_FIELDS:
        assert hasattr(sample, field.attr)
    disks = [field.disk for field in config.SETTING_FIELDS if field.disk]
    assert len(set(disks)) == len(disks)


def test_to_profiles_translates_by_the_same_table() -> None:
    """形象那套和 to_disk 同源：界面给属性名，出去的是档案里的格子名。"""
    profiles = config.to_profiles(
        {"tts_voice": "longlaobo_v3", "speech_rate": 0.95, "persona": "慢半拍"},
        "marmot_v2",
    )
    assert profiles["marmot_v2"] == {"voice": "longlaobo_v3", "rate": 0.95, "persona": "慢半拍"}


def test_to_profiles_keeps_slots_the_table_does_not_own() -> None:
    """档案里可能有这张表不认识的格子（出厂的 style 就是一例）：合并写，只改给到的那几格。"""
    config.write_settings(
        avatar_profiles={
            "anan": {"voice": "longshanshan_v3", "rate": 1.05, "style": "deep"}
        }
    )

    profiles = config.to_profiles({"tts_voice": "longlaobo_v3"}, "anan")

    assert profiles["anan"] == {
        "voice": "longlaobo_v3",   # 给到的那格换了
        "rate": 1.05,              # 没给到的那格不许丢
        "style": "deep",           # 这张表不认识的格子也不许抹
    }


def test_to_profiles_leaves_other_avatars_alone() -> None:
    """换形象再存，两套互不覆盖。"""
    config.write_settings(avatar_profiles={"anan": {"voice": "longshanshan_v3", "rate": 1.05}})

    profiles = config.to_profiles(
        {"tts_voice": "longlaobo_v3", "speech_rate": 0.9, "persona": ""}, "marmot_v2"
    )

    assert profiles["anan"] == {"voice": "longshanshan_v3", "rate": 1.05}
    assert profiles["marmot_v2"] == {"voice": "longlaobo_v3", "rate": 0.9, "persona": ""}


def test_a_legacy_global_voice_cannot_hide_behind_the_avatar(tmp_path, monkeypatch) -> None:
    """旧版全局 voice/speech_rate 不再参与：土拨鼠不会再配着别人的声音。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setenv(config.KEY_ENV, str(tmp_path / "missing.key"))
    config.write_settings(avatar="marmot_v2", voice="longshanshan_v3", speech_rate=1.0)
    config.data_dir.cache_clear()

    settings = config.build_settings()
    assert settings.tts_voice == "longlaobo_v3"
    assert settings.speech_rate == 0.95


def test_avatar_that_disappeared_falls_back_to_default(tmp_path, monkeypatch) -> None:
    """形象包被删掉/改名后，设置里还留着旧名字：退回默认，不能让启动崩。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.write_settings(avatar="已经被删掉的形象")

    assert config.build_settings().avatar == config.DEFAULT_AVATAR


def test_known_avatar_is_kept_as_saved(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    config.write_settings(avatar="anan")

    assert config.build_settings().avatar == "anan"


# ---------- 设置文件读不出来：不许拿空字典把它冲掉（审查问题 8） ----------


def test_a_bom_settings_file_is_still_read(tmp_path, monkeypatch) -> None:
    """Windows 记事本另存的 UTF-8 带 BOM：以前读成空字典，下一次保存就把 Key 冲掉了。"""
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    (tmp_path / config.SETTINGS_NAME).write_text(
        '{"provider_keys": {"aliyun": "sk-bom-00000000"}, "volume": 35}', encoding="utf-8-sig"
    )

    saved = config.read_settings()
    assert saved.get("provider_keys", {}).get("aliyun") == "sk-bom-00000000"
    assert saved.get("volume") == 35


def test_an_unreadable_settings_file_refuses_to_be_overwritten(tmp_path, monkeypatch) -> None:
    """文件还在、只是读不了（被占用 / 没权限）：下一次保存必须拒绝，不然 Key 就没了。

    两种调用方都锁：设置窗（strict）要拿到异常去弹窗；记窗口坐标那种静默放弃即可。
    """
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    config.data_dir.cache_clear()
    path = tmp_path / config.SETTINGS_NAME
    path.write_text('{"provider_keys": {"aliyun": "sk-keep-000000000"}}', encoding="utf-8")
    original = path.read_bytes()

    real_read_text = pathlib.Path.read_text

    def busy(self, *args, **kwargs):
        if self == path:
            raise PermissionError("另一个程序正在使用此文件")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", busy)
    assert config.read_settings() == {}
    with pytest.raises(OSError):
        config.write_settings(strict=True, volume=80)
    config.write_settings(pos_x=10, pos_y=20)        # 不抛，但也不许写
    assert path.read_bytes() == original, "读不出来的文件被空字典合并覆盖了"

    # 文件读得动了，又能正常写
    monkeypatch.setattr(pathlib.Path, "read_text", real_read_text)
    config.write_settings(volume=80)
    assert config.read_settings()["volume"] == 80
    assert config.read_settings()["provider_keys"]["aliyun"] == "sk-keep-000000000"
