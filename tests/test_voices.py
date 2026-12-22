"""音色名单：设置窗里能翻到的每一个，都得是阿里 v3-flash 那一段里真有的。

名单是照官方音色列表手抄的，抄错一个字母老师就点不出声（2026-10-24 就栽过：
名字漏了 _v3 后缀，报 418，被当成"平台只有一个音色"用了一个月）。
"""

from __future__ import annotations

from digital_human.config import DEFAULT_VOICE
from digital_human.models import VOICES, describe


def test_the_running_default_is_the_first_entry() -> None:
    """翻不出声时退回第一项；第一项必须就是默认音色，不然退回等于换人。"""
    assert VOICES[0].id == DEFAULT_VOICE


def test_voice_ids_are_unique_and_complete() -> None:
    ids = [voice.id for voice in VOICES]
    assert len(ids) == len(set(ids))
    assert all(voice_id.strip() for voice_id in ids)


def test_every_voice_carries_the_official_description() -> None:
    for voice in VOICES:
        assert voice.name, voice.id
        assert voice.trait, voice.id
        assert voice.age, voice.id
        assert voice.gender, voice.id
        assert voice.scene, voice.id


def test_only_the_voices_that_really_support_it_advertise_it() -> None:
    """「可设情感 / 可设方言」是官方逐个标的，别给不支持的音色吹这个。"""
    by_id = {voice.id: voice for voice in VOICES}
    assert "可设情感" in describe(by_id["longanyang"])
    assert "可设方言" in describe(by_id["longanhuan_v3"])
    assert "可设" not in describe(by_id["longshanshan_v3"])


def test_the_small_print_complements_the_box() -> None:
    """框里写的就是"名字 · 特质"，下面那行再抄一遍就浪费一行字。"""
    by_id = {voice.id: voice for voice in VOICES}
    voice = by_id["longanyun_v3"]
    text = describe(voice)
    assert voice.trait not in text
    assert voice.gender in text and voice.age in text and voice.scene in text
