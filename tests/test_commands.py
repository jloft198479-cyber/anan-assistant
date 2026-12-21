"""命令判定：只认整句，别把老师的话当命令。"""

from __future__ import annotations

import pytest

from digital_human import commands


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("/重来", "forget"),
        ("／重来", "forget"),          # 全角斜杠：中文输入法下很常见
        ("/退出", "quit"),
        ("  /重来  ", "forget"),
    ],
)
def test_typed_commands(text, expect):
    assert commands.parse(text, typed=True) == expect


def test_clear_command_is_gone():
    """`/清空` 整条砍掉（D34）：它零独占能力，留着只是多一个歧义源头。

    认不出来就当未知命令回一句——表里留个名字但没功能，比这更糟。
    """
    assert commands.parse("/清空", typed=True) == commands.UNKNOWN
    assert commands.parse("清空", typed=False) is None
    assert "清空" not in commands.NAMES.values()


def test_the_end_command_is_gone():
    """共识删掉 `/下课`：记录本来就是边讲边写，用不着老师操心收尾。"""
    assert commands.parse("/下课", typed=True) == commands.UNKNOWN
    assert commands.parse("下课", typed=False) is None


def test_roll_call_and_quiet_commands_are_gone():
    """`/点名` `/安静` 随班级一起砍（OPT-2026-11-05）：认不出来就当未知命令回一句。

    留在表里但没功能更糟——老师打了斜杠，它一声不吭。
    """
    assert commands.parse("/点名", typed=True) == commands.UNKNOWN
    assert commands.parse("/安静", typed=True) == commands.UNKNOWN
    assert commands.parse("点名", typed=False) is None
    assert commands.parse("安静一下", typed=False) is None


def test_typed_without_slash_is_just_a_question():
    # 打字这条路斜杠是"我在下命令"的标记，没带就是普通提问
    assert commands.parse("重来", typed=True) is None
    assert commands.parse("清空黑板", typed=True) is None


@pytest.mark.parametrize(
    "text",
    [
        "我们重来一遍这道题",          # 沾了"重来"但整句不是命令
        "这道题重来一次",              # 不在句首也算整句不等
        "我们下课再讲",
        "大家安静一下，看黑板",
        "你点名叫一下他",
        "重来个",
        "重来重来",
    ],
)
def test_sentences_that_only_contain_a_command_word_are_questions(text):
    assert commands.parse(text, typed=False) is None


def test_spoken_quit_is_refused():
    # 退出不可逆：语音误识别一次就把助教关了
    assert commands.parse("退出", typed=False) == commands.TYPED_ONLY
    assert commands.parse("退出。", typed=False) == commands.TYPED_ONLY


@pytest.mark.parametrize("text", ["重来", "重来。", "重来吧", "重来吧？"])
def test_spoken_forget_is_refused(text):
    """重来会把当前这份忘掉重读：跟退出一样只收打字。

    老师顺口说一句"重来吧"，不能被听成"把这份文件忘干净"。
    """
    assert commands.parse(text, typed=False) == commands.TYPED_ONLY


@pytest.mark.parametrize("text", ["/", "/xxx", "/重来个", "/ "])
def test_unknown_slash_is_not_sent_to_the_model(text):
    assert commands.parse(text, typed=True) == commands.UNKNOWN


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_is_not_a_command(text):
    assert commands.parse(text or "", typed=True) is None


def test_hint_lists_only_public_commands():
    hint = commands.hint()
    assert "/重来" in hint
    for gone in ("/清空", "/点名", "/安静", "/退出", "/下课"):
        assert gone not in hint, "砍掉的命令和不宣传的命令都不许出现在回执里"


def test_match_lists_public_commands_by_prefix():
    """`/` 候选窗的过滤：只列宣传中的那一条，边打边收窄。"""
    assert commands.match("") == ["重来"]
    assert commands.match("重") == ["重来"]
    assert commands.match("清") == [], "清空已砍，别再出现在候选里"
    assert commands.match("点") == [], "点名已砍，别再出现在候选里"
    assert commands.match("安") == []
    assert commands.match("退出") == [], "退出不宣传，候选窗里不出现"
    assert commands.match("下课") == []
    assert commands.match("abc") == []
