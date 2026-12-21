"""形象包生成器的抠图与"洞"检查。

这两条锁的是同一件真事故：AI 出的角色图，眼白常常跟背景同色，老抠图法
（全图按颜色差算透明）会把眼白一起打穿。桌面上人眼看到的是背后透出来的
东西，于是被说成"有一只眼睛会变红"。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageFilter

SRC = Path(__file__).resolve().parents[1] / "形象定制包" / "形象包生成器" / "make_pack.py"
pytestmark = pytest.mark.skipif(
    not SRC.is_file(),
    reason="形象包生成器属于本机私有素材工具，不在公开/在线构建快照里",
)


@pytest.fixture(scope="module")
def mp():
    if not SRC.is_file():
        pytest.skip("本机没有形象包生成器")
    spec = importlib.util.spec_from_file_location("make_pack", SRC)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _face_ish(bg: tuple[int, int, int] = (250, 250, 250)) -> Image.Image:
    """造一张最小复现图：一块"身体"，中间挖一个跟背景同色的"眼白"。"""
    im = Image.new("RGB", (120, 120), bg)
    for y in range(20, 101):
        for x in range(20, 101):
            im.putpixel((x, y), (120, 80, 50))
    for y in range(50, 70):
        for x in range(50, 70):
            im.putpixel((x, y), bg)      # 眼白：颜色和背景一模一样
    return im


def _old_cutout(mp, im: Image.Image) -> Image.Image:
    """改之前那版（全图按颜色差），只为证明新检查不是空转。"""
    im = im.convert("RGBA")
    rgb = im.convert("RGB")
    bg = mp.guess_bg(rgb)
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg)).convert("L")
    alpha = diff.point(lambda v: int(min(255.0, max(0.0, (v - mp.T0) * 255.0 / (mp.T1 - mp.T0)))))
    alpha = alpha.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.6))
    out = im.copy()
    out.putalpha(alpha)
    return out


def test_eye_white_stays_opaque_and_is_reported(mp) -> None:
    """被身体包住的白，必须实心留着，同时计入"围住的白"。"""
    out, enclosed = mp.cutout(_face_ish())
    alpha = out.split()[3]

    assert alpha.getpixel((2, 2)) == 0            # 外面是背景：透明
    assert alpha.getpixel((60, 60)) == 255        # 眼白是角色的一部分：不能打穿
    assert enclosed == 20 * 20                    # 体检值报出来，人才知道这张有白
    assert mp.inner_holes(alpha) == 0


def test_inner_holes_flags_the_old_cutout(mp) -> None:
    """反向校准：换回老抠图法，这只眼必须被判成洞。"""
    alpha = _old_cutout(mp, _face_ish()).split()[3]

    assert alpha.getpixel((60, 60)) == 0
    assert mp.inner_holes(alpha) == 20 * 20


def test_a_real_transparent_png_is_left_alone(mp) -> None:
    """本来就带透明通道的图不要二次抠，免得把半透明边缘啃掉。"""
    im = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    im.paste((10, 200, 90, 255), (10, 10, 30, 30))
    out, enclosed = mp.cutout(im)

    assert out.tobytes() == im.tobytes()
    assert enclosed == 0
