"""把「一开口就顺手改了袍子」的说话帧，改成只换嘴：嘴那一块从 AI 出的图上抠下来，贴到待机上。

用法（默认就地改土拨鼠包）：

    python tools/make_mouth_frames.py
    python tools/make_mouth_frames.py --pack web/assets/characters/marmot_v2 --dry-run

为什么必须这样做：AI 每出一张都会在全身留微差（实测身体区 4000–9000 个像素），
两张轮着切就是"说话时脸在飘"。只把嘴贴过来，三帧之间就只有嘴不同。

产出（名字沿用数字后缀，`形象定制包/形象包生成器` 的命名正则只认数字）：
    speaking-0.webp  大张（源＝原 speaking-0）
    speaking-1.webp  闭嘴（原样不动，与 idle 逐像素相同）
    speaking-2.webp  半开（源＝mouth-e）

原件一律先备份到 `frames/_src/`，跑两次不会覆盖已备份的原件。
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

# 嘴这一块在整图上的相对位置（按宽/高取比例）。476×635 原图上约等于
# x 160–335、y 205–312——实测两张口型帧的嘴部变化都落在 y 220–300 里，外面留了余量。
MOUTH_BOX = (0.336, 0.323, 0.704, 0.491)
FEATHER = 12

# 输出名 -> 源文件名。**原料放 `frames/_src/` 的要带 `_src/` 前缀**：
# 包目录里只留挂进 avatar.json 的帧，不挂包的原料（mouth-e 就是）不留在 frames/ 根下，
# 否则会跟着包一起发出去（265 KB 白占）。
JOBS = {"speaking-0": "speaking-0", "speaking-2": "_src/mouth-e"}


def _feathered_mask(size: tuple[int, int], feather: int) -> Image.Image:
    w, h = size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rectangle(
        [feather, feather, w - feather, h - feather], fill=255)
    return mask.filter(ImageFilter.GaussianBlur(feather / 2))


def _diff(a: Image.Image, b: Image.Image, box: tuple[int, int, int, int] | None = None) -> int:
    import numpy as np

    left, top, right, bottom = box or (0, 0, a.width, a.height)
    x = np.asarray(a.crop((left, top, right, bottom)).convert("RGB")).astype(int)
    y = np.asarray(b.crop((left, top, right, bottom)).convert("RGB")).astype(int)
    return int((np.abs(x - y).max(axis=2) > 40).sum())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack", default="web/assets/characters/marmot_v2")
    parser.add_argument("--base", default="idle-0.webp")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    frames = Path(args.pack) / "frames"
    idle = Image.open(frames / args.base).convert("RGBA")
    w, h = idle.size
    box = (round(MOUTH_BOX[0] * w), round(MOUTH_BOX[1] * h),
           round(MOUTH_BOX[2] * w), round(MOUTH_BOX[3] * h))
    src_dir = frames / "_src"
    src_dir.mkdir(exist_ok=True)

    for out_name, src_name in JOBS.items():
        out_path = frames / f"{out_name}.webp"
        src_path = frames / f"{src_name}.webp"
        if not src_path.exists():
            raise SystemExit(f"找不到源图 {src_path}")
        source = Image.open(src_path).convert("RGBA")
        if source.size != idle.size:
            raise SystemExit(f"{src_name} 尺寸 {source.size} 和待机 {idle.size} 不一致")

        # 源图本来就在 _src/ 里的（mouth-e 这种原料），它自己就是原件：
        # 再备一份只会多出一个字节相同的副本，跑一次多一个。
        if src_path.parent != src_dir:
            backup = src_dir / f"{src_path.stem}-orig{src_path.suffix}"
            if not backup.exists():
                shutil.copy2(src_path, backup)

        crop = source.crop(box)
        out = idle.copy()
        out.paste(crop, box[:2], _feathered_mask(crop.size, FEATHER))

        outside = _diff(out, idle, (0, 0, w, box[1])) \
            + _diff(out, idle, (0, box[3], w, h)) \
            + _diff(out, idle, (0, box[1], box[0], box[3])) \
            + _diff(out, idle, (box[2], box[1], w, box[3]))
        moved = _diff(out, idle, box)
        if outside:
            raise SystemExit(f"{out_name}: 嘴外被带动 {outside} 像素，别写盘")
        if moved < 200:
            raise SystemExit(f"{out_name}: 嘴几乎没变化（{moved} 像素），源图选错了？")

        print(f"{out_name:12s} <- {src_name:10s} 嘴内改动 {moved:5d}  嘴外差异 {outside}")
        if not args.dry_run:
            out.save(out_path, format="WEBP", lossless=True)


if __name__ == "__main__":
    main()
