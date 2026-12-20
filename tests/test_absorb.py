"""吸附盘的那四个纯函数。

它们只在老师拖文件靠近小人那一刻跑，算错了的表现是"手偏 5 厘米松手，
文件没接住"——人眼看不出来，只能靠这几条用例盯住边界。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from digital_human.pet import (
    ABSORB_FLOOR,
    ABSORB_PX,
    _absorb_layer,
    _dilate_rows,
    _dist_to_rows,
    _row_intervals,
    _silhouette_rows,
)


def _alpha(shape: tuple[int, int], pixels: list[tuple[int, int]]) -> np.ndarray:
    block = np.zeros(shape, np.uint8)
    for y, x in pixels:
        block[y, x] = 255
    return block


# ---------- 每行的可见区间 ----------


def test_row_intervals_finds_first_and_last_pixel_per_row() -> None:
    alpha = _alpha((4, 10), [(0, 3), (0, 5), (2, 1), (2, 8)])
    rows = _row_intervals(alpha)

    assert rows.shape == (4, 2)
    assert tuple(rows[0]) == (3, 5)
    assert tuple(rows[1]) == (-1, -1)       # 空行：不能记成 (0, 0)，否则会被当成"这行有东西"
    assert tuple(rows[2]) == (1, 8)
    assert tuple(rows[3]) == (-1, -1)


def test_row_intervals_ignores_barely_visible_pixels() -> None:
    """alpha 7 是几乎透明的抗锯齿边，不能算进轮廓，否则盘会胖出一圈。"""
    alpha = np.zeros((1, 6), np.uint8)
    alpha[0, 0] = 7
    alpha[0, 5] = 8
    assert tuple(_row_intervals(alpha)[0]) == (5, 5)


# ---------- 往外胖成一个圆盘 ----------


def test_dilate_makes_a_disc_around_one_pixel() -> None:
    alpha = _alpha((21, 101), [(10, 50)])
    dil = _dilate_rows(_row_intervals(alpha), 10)

    assert tuple(dil[10]) == (40, 60)        # 正中一行最宽：±半径
    assert tuple(dil[0]) == (50, 50)         # 上下各 10 行：正好够着，宽度 0
    assert tuple(dil[20]) == (50, 50)


def test_dilate_leaves_rows_beyond_the_radius_empty() -> None:
    """半径 5：上下第 6 行就不该再有东西，别把空行写成 0 宽区间。"""
    alpha = _alpha((30, 21), [(10, 10)])
    dil = _dilate_rows(_row_intervals(alpha), 5)

    assert tuple(dil[4]) == (-1, -1)
    assert tuple(dil[5]) == (10, 10)
    assert tuple(dil[15]) == (10, 10)
    assert tuple(dil[16]) == (-1, -1)


def test_dilate_clips_the_disc_to_the_left_edge_instead_of_losing_the_row() -> None:
    """盘跑出画面时起点收到 0：记成 -1 会被下游当成"这行没东西"整行不画。"""
    alpha = _alpha((11, 21), [(5, 0)])
    dil = _dilate_rows(_row_intervals(alpha), 4)

    assert tuple(dil[5]) == (0, 4)


# ---------- 光标离小人多远 ----------


def test_distance_is_zero_when_the_cursor_is_on_the_pixel() -> None:
    rows = _row_intervals(_alpha((11, 21), [(5, 10)]))
    assert _dist_to_rows(rows, 10, 5) == 0.0


def test_distance_measures_the_nearest_visible_pixel() -> None:
    rows = _row_intervals(_alpha((11, 21), [(5, 10)]))
    assert _dist_to_rows(rows, 14, 9) == pytest.approx(math.hypot(4, 4))
    assert _dist_to_rows(rows, 10, 0) == pytest.approx(5.0)


def test_distance_with_nothing_drawn_is_far_enough() -> None:
    rows = np.full((5, 2), -1, np.int32)
    assert _dist_to_rows(rows, 3, 3) >= 1e9


# ---------- 画面层与命中蒙版 ----------


def test_absorb_layer_keeps_the_whole_radius_hittable_without_painting_anything() -> None:
    """接住范围照旧铺满半径，但画面上一个可见像素都不许有（光晕已去掉）。

    小人现在是靠表情告诉老师"松手就给我"，光晕只会挡脸。这条用例专门盯住
    "别哪天又有人往这层里画东西"。
    """
    n = ABSORB_PX * 2 + 3
    c = n // 2
    alpha = _alpha((n, n), [(c, c)])
    rows = _row_intervals(alpha)
    layer, mask = _absorb_layer(rows, n, n)

    assert layer.shape == (n, n, 4)
    assert mask.shape == (n, n)
    assert mask[c, c] == 255                              # 盘里：接得住
    assert mask[c, c + ABSORB_PX] == 255                  # 正好在边上：松手也算
    assert mask[c, c + ABSORB_PX + 1] == 0                # 出了半径：还回去
    # 整层都是那点看不出的底色，没有任何一处比它更实
    assert layer[:, :, 3].max() == ABSORB_FLOOR
    assert layer[c, c, 3] == ABSORB_FLOOR
    assert layer[c, c, 0] == 0                            # 预乘过：颜色不能是满值，否则闪白


def test_absorb_layer_survives_a_disc_wider_than_the_window() -> None:
    """小人贴窗口边时命中区被窗口边界剪掉：不能越界，也不能把整行漏掉。"""
    alpha = _alpha((41, 41), [(20, 20)])
    layer, mask = _absorb_layer(_row_intervals(alpha), 41, 41)

    assert mask[20, 0] == 255
    assert mask[20, 40] == 255
    assert layer[20, 0, 3] == ABSORB_FLOOR   # 离轮廓太远：只剩看不出的底色


def test_silhouette_rows_are_placed_in_frame_coordinates() -> None:
    """轮廓从人物图层搬进整帧坐标：亮边要贴着小人，不能贴着状态条。"""
    alpha = _alpha((3, 4), [(1, 1), (1, 2)])
    rows = _silhouette_rows(alpha, width=10, height=6, top=2, left=3)

    assert tuple(rows[0]) == (-1, -1)       # 人物上方的空行
    assert tuple(rows[3]) == (4, 5)         # 第 1 行像素 → 窗口第 3 行，列偏 3
    assert tuple(rows[5]) == (-1, -1)       # 人物下方的空行


def test_absorb_radius_is_generous_enough_to_be_forgiving() -> None:
    """吸附半径是"手偏几厘米也接得住"的承诺，别钉死成数字：只要不小于 4cm 就行。"""
    assert ABSORB_PX >= 150
