"""形象包体检：跑一遍就知道老师（或 AI）做的图合不合格。

用法（在形象包的 frames/ 目录里跑）：

    python check_avatar.py

画布尺寸从上一级 avatar.json 的 `canvas` 读；没有就按 768×1024 估。
规则来源：`docs/数字人形象素材标准.md` §9.1，六条断言对应六件最要命的事——
底板带投影、尺寸不一致、没画上东西或顺手改了别处、六张嘴不在同一位置、
肩关节露洞、头太小表情白做。

没有对应部件的形象，把 `parts` / `mouths` 里多余的名字删掉即可，
脚本不用改别的。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PIL import Image, ImageChops

PARTS = ["eye_closed", "eye_squint", "brow_up", "brow_down",
         "mouth_m", "mouth_i", "mouth_u", "mouth_e", "mouth_o", "mouth_a"]
MOUTHS = ["mouth_m", "mouth_i", "mouth_u", "mouth_e", "mouth_o", "mouth_a"]
TARGET_W = 238     # 目标显示宽度；换显示端就改这个数
MIN_HEAD_PX = 90   # 显示尺寸下头高至少 90px，否则 6 档口型分不开


def pick(name: str) -> str | None:
    for suffix in (".png", ".webp"):
        if os.path.exists(name + suffix):
            return name + suffix
    return None


def diff_bbox(a: Image.Image, b: Image.Image):
    """只比较"至少有一边可见"的区域；透明处的 RGB 差异不算改动。"""
    visible = ImageChops.lighter(a.getchannel("A"), b.getchannel("A"))
    mask = visible.point(lambda v: 255 if v > 8 else 0).convert("RGB")
    delta = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    return ImageChops.multiply(delta, mask).getbbox()


def main() -> None:
    spec_path = Path("../avatar.json")
    spec = json.loads(spec_path.read_text(encoding="utf-8")) if spec_path.exists() else {}
    canvas = tuple(spec.get("canvas") or (768, 1024))

    base_path = pick("base") or pick("body")
    assert base_path, "找不到 base 或 body —— 底板是整套的根，必须先有"
    base = Image.open(base_path).convert("RGBA")

    # 1. 底板不能有大面积半透明羽化（=投影/外发光）
    alpha = base.getchannel("A").tobytes()
    soft = sum(1 for p in alpha if 1 <= p <= 250)
    assert soft / len(alpha) < 0.06, (
        f"底板半透明像素 {soft / len(alpha):.0%}，八成是投影或光晕，抠不干净")
    print(f"底板半透明像素 {soft / len(alpha):.1%}  OK")

    # 2. 尺寸全部一致（按逻辑画布算，2 倍图自动放宽）
    for name in PARTS:
        found = pick(name)
        if not found:
            continue
        im = Image.open(found)
        ratio = im.width / canvas[0]
        expect = (round(canvas[0] * ratio), round(canvas[1] * ratio))
        assert im.size == expect, f"{name} 尺寸是 {im.size}，应为 {expect}"
        print(f"{name:12s} 尺寸 {im.size}  OK")

    # 3. 部件图只许改一小块；改动区域过大会暴露"顺手改了别处"
    for name in PARTS:
        found = pick(name)
        if not found:
            continue
        im = Image.open(found).convert("RGBA")
        box = diff_bbox(im, base)
        if not box:
            raise AssertionError(f"{name} 和底板一模一样——这张没画上东西")
        ratio = (box[2] - box[0]) * (box[3] - box[1]) / (im.width * im.height)
        assert ratio < 0.15, (
            f"{name} 动了 {ratio:.0%} 的画面，超过 15%："
            f"要么顺手改了别处，要么整张图被挪动过")
        print(f"{name:12s} 改动框 {box}  占比 {ratio:.1%}  OK")

    # 4. 六张嘴的中心必须彼此接近——说话时嘴乱飞，一眼就能看出来
    if all(pick(n) for n in MOUTHS):
        centers = []
        for name in MOUTHS:
            box = diff_bbox(Image.open(pick(name)).convert("RGBA"), base)
            centers.append(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
        spread_x = max(c[0] for c in centers) - min(c[0] for c in centers)
        spread_y = max(c[1] for c in centers) - min(c[1] for c in centers)
        width, height = Image.open(pick("mouth_m")).size
        assert spread_x < 0.03 * width, f"六张嘴横向中心差 {spread_x:.0f}px，嘴在飘"
        assert spread_y < 0.04 * height, f"六张嘴纵向中心差 {spread_y:.0f}px，嘴在飘"
        print(f"六张嘴中心离散 {spread_x:.0f}×{spread_y:.0f}px  OK")

    # 5. 手臂抬起后不许露洞（没有 arm 就跳过）
    #    真正的洞不在肩点，在"手臂原来盖住的那块地方"——
    #    抬手后它露出来了，所以 body 在那里必须已经补全（皮肤/衣服），不能是空白。
    arm = pick("arm")
    if arm:
        body_file = pick("body")
        assert body_file, "有 arm 就必须有 body（不能还用 base）"
        body = Image.open(body_file).convert("RGBA")
        arm_img = Image.open(arm).convert("RGBA")
        region = arm_img.getchannel("A").getbbox()
        assert region, "arm 是全透明的——没有手臂"
        holes = sum(1 for v in body.crop(region).getchannel("A").tobytes() if v < 10)
        assert holes == 0, (
            f"手臂原位置有 {holes} 个透明像素：抬手后会露出空洞。"
            f"抹手臂时要把这块补成皮肤/衣服，不能留空")
        print(f"手臂原位置已补全  OK（{region}）")

    # 6. 脸够不够大——"半身还是全身"唯一真正要紧的判据
    if "head" in spec:
        head_h = spec["head"][3]
        need = MIN_HEAD_PX * canvas[0] / TARGET_W
        assert head_h >= need, (
            f"头高 {head_h}px，需要 ≥ {need:.0f}px（= 显示 {TARGET_W}px 宽下 90px）。"
            f"头太小，6 档口型分不清——要么把头画大（Q 版 / 半身），"
            f"要么加大 TARGET_W 走大屏，别硬上写实全身像")
        print(f"头高 {head_h}px / 需要 {need:.0f}px  OK"
              f"（显示后约 {head_h * TARGET_W / canvas[0]:.0f}px）")
    else:
        print("avatar.json 没填 head —— 第 6 条跳过，但强烈建议补上")

    print("\n机器能查的六条全过。剩下七条要靠人眼：并排看、叠着看、眨眼、")
    print("说话、抬手、藏起手臂、按目标尺寸看一遍（标准 §9.2）。")


if __name__ == "__main__":
    main()
