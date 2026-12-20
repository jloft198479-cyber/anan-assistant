"""文件标签条：显示哪三份、每个写什么字、超出几份。"""

from __future__ import annotations

from digital_human import tags


def test_the_deck_is_always_first() -> None:
    row = tags.row(["D:/课/教案.md", "D:/课/7.2.pptx", "D:/课/书.pdf"], "D:/课/7.2.pptx")
    assert row.tags[0].path == "D:/课/7.2.pptx"
    assert row.tags[0].is_deck is True
    assert all(tag.is_deck is False for tag in row.tags[1:])


def test_the_newest_dragged_come_next() -> None:
    """清单是拖入顺序，最后一份最新：标签要显示"刚拖进来的"那几份。"""
    row = tags.row(["a.md", "b.md", "c.md", "d.md"])
    assert [tag.full for tag in row.tags] == ["d.md", "c.md", "b.md"]
    assert row.hidden == 1


def test_a_deck_outside_the_list_still_takes_the_first_slot() -> None:
    """正在放映的课件不一定在清单里（老师直接放的），但它必须露脸。"""
    row = tags.row(["a.md", "b.md"], "D:/别处/放映中.pptx")
    assert row.tags[0].full == "放映中.pptx"
    assert row.tags[0].is_deck is True
    assert [tag.full for tag in row.tags[1:]] == ["b.md", "a.md"]


def test_only_three_go_on_the_line_and_the_rest_become_a_count() -> None:
    row = tags.row([f"资料{index}.md" for index in range(12)])
    assert len(row.tags) == tags.MOST
    assert row.hidden == 12 - tags.MOST


def test_a_label_keeps_five_characters_at_most() -> None:
    """条不能变宽：只留几个字，全名走悬停气泡。"""
    row = tags.row(["七年级上册第一单元教案.docx"])
    assert row.tags[0].label == "七年级上册"
    assert row.tags[0].full == "七年级上册第一单元教案.docx"


def test_the_same_file_twice_shows_once() -> None:
    row = tags.row(["C:/课/教案.md", "c:/课/教案.md"])
    assert len(row.tags) == 1


def test_an_empty_lesson_has_an_empty_row() -> None:
    row = tags.row([])
    assert row.tags == ()
    assert row.hidden == 0


def test_the_row_key_changes_only_when_something_visible_changes() -> None:
    """一样就不用重画：条每帧都跟着桌宠重摆，白重画会闪。"""
    first = tags.row(["a.md", "b.md"], "b.md")
    again = tags.row(["a.md", "b.md"], "b.md")
    assert first.key() == again.key()

    moved = tags.row(["a.md", "b.md"], "a.md")
    assert moved.key() != first.key()


def test_two_files_with_the_same_name_do_not_look_the_same() -> None:
    """同一份课件另存了 PDF：主干都取前 5 字，画出来一模一样就分不清点哪份。

    后一枚退成扩展名（PDF），当前课本保住主干——老师一眼就知道亮的那枚是 pptx。
    """
    row = tags.row(
        ["D:/课/函数的极限.pptx", "D:/课/函数的极限.pdf"], "D:/课/函数的极限.pptx"
    )
    assert [tag.label for tag in row.tags] == ["函数的极限", "PDF"]
    assert row.tags[0].is_deck is True
    # 气泡里还是全名，带扩展名
    assert row.tags[1].full == "函数的极限.pdf"


