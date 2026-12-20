"""把"闭眼＋张嘴笑"的 blink 帧修成"闭眼＋闭嘴"：只把眼睛那一块贴到待机上。

用法（默认就地修改土拨鼠包）：

    python tools/make_blink_closed.py
    python tools/make_blink_closed.py --pack web/assets/characters/anan

为什么要这一步：土拨鼠的 blink-0 是"闭眼＋张嘴笑"，说话中拿它眨眼会突然咧嘴；
把 blink 的眼睛区羽化贴到 idle 上，嘴保持闭嘴，就得到一张能用在任何场合的眨眼帧。

原图会被搬到 frames/_src/blink-smile-0.webp 留底（`_src/` 不在 avatar.json 里，
不参与加载，也不会被当成孤儿帧）。跑两次不会覆盖已经备份的原件。
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

# 眼区在整图上的相对位置（按宽度/高度取比例，换分辨率不用改参数）。
# 土拨鼠 476×635 的原图上约等于 x 110–370、y 95–200。
EYE_BOX = (0.23, 0.15, 0.78, 0.315)
FEATHER = 16          # 羽化半径（原图像素）：太小有硬边，太大把眉毛糊掉
MOUTH_BOX = (0.35, 0.34, 0.66, 0.49)   # 只用来校验"嘴没被带动"


def _feathered_mask(size: tuple[int, int], feather: int) -> Image.Image:
    """中间全实、四周羽化的矩形遮罩。"""
    w, h = size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rectangle(
        [feather, feather, w - feather, h - feather], fill=255)
    return mask.filter(ImageFilter.GaussianBlur(feather / 2))


def _clear_diff(a: Image.Image, b: Image.Image, box: tuple[int, int, int, int]) -> int:
    """两张图在 box 里的显著差异像素数（RGB 任一通道差 >40）。"""
    import numpy as np

    x = np.asarray(a.crop(box).convert("RGB")).astype(int)
    y = np.asarray(b.crop(box).convert("RGB")).astype(int)
    return int((np.abs(x - y).max(axis=2) > 40).sum())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack", default="web/assets/characters/marmot_v2")
    parser.add_argument("--idle", default="idle-0.webp")
    parser.add_argument("--blink", default="blink-0.webp")
    args = parser.parse_args()

    frames = Path(args.pack) / "frames"
    idle_path, blink_path = frames / args.idle, frames / args.blink
    if not idle_path.exists() or not blink_path.exists():
        raise SystemExit(f"找不到 {idle_path} 或 {blink_path}")

    idle = Image.open(idle_path).convert("RGBA")
    blink = Image.open(blink_path).convert("RGBA")
    if idle.size != blink.size:
        raise SystemExit(f"两张尺寸不一致：{idle.size} vs {blink.size}")

    w, h = idle.size
    box = (round(EYE_BOX[0] * w), round(EYE_BOX[1] * h),
           round(EYE_BOX[2] * w), round(EYE_BOX[3] * h))
    mouth = (round(MOUTH_BOX[0] * w), round(MOUTH_BOX[1] * h),
             round(MOUTH_BOX[2] * w), round(MOUTH_BOX[3] * h))

    src = frames / "_src"
    src.mkdir(exist_ok=True)
    backup = src / f"blink-smile{blink_path.suffix}"
    if not backup.exists():
        shutil.copy2(blink_path, backup)
        print(f"原件已备份 -> {backup}")

    crop = blink.crop(box)
    out = idle.copy()
    out.paste(crop, box[:2], _feathered_mask(crop.size, FEATHER))

    moved_mouth = _clear_diff(out, idle, mouth)
    moved_eye = _clear_diff(out, idle, box)
    if moved_mouth:
        raise SystemExit(f"嘴被带动了（{moved_mouth} 像素），羽化太大或眼框太低，别写盘")
    if moved_eye < 200:
        raise SystemExit("眼区几乎没变化——blink 和 idle 的眼睛本来就一样？")

    out.save(blink_path, format="WEBP", lossless=True)
    print(f"写入 {blink_path}：眼区改动 {moved_eye} 像素，嘴部差异 {moved_mouth}")


if __name__ == "__main__":
    main()
