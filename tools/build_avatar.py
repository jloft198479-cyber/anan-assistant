"""把一组整图表情做成形象包：裁掉透明边、按身高对齐、统一画布，输出小尺寸 webp。

用法：
    python tools/build_avatar.py 土拨鼠 web/assets/characters/hamster_red

源目录里要有 avatar.json（states 写状态对应的原图），产出目录里会有
avatar.json + frames/*.webp，桌宠运行时就只读产出目录。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image

DEFAULT_HEIGHT = 340
DEFAULT_FPS = 8.0


def _normalize(path: Path, height: int) -> Image.Image:
    image = Image.open(path).convert("RGBA")
    box = image.getbbox()
    if box:
        image = image.crop(box)
    scale = height / image.height
    width = max(1, round(image.width * scale))
    return image.resize((width, height), Image.LANCZOS)


def build(source: Path, target: Path) -> dict:
    spec = json.loads((source / "avatar.json").read_text(encoding="utf-8"))
    states = spec.get("states") or {}
    if "idle" not in states:
        raise SystemExit("avatar.json 里必须有 idle")
    height = int(spec.get("height") or DEFAULT_HEIGHT)

    normalized: dict[str, list[Image.Image]] = {}
    for state, files in states.items():
        normalized[state] = [_normalize(source / name, height) for name in files]

    canvas_w = max(image.width for group in normalized.values() for image in group)
    frames_dir = target / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for stale in frames_dir.glob("*.webp"):
        stale.unlink()

    out_states: dict[str, list[str]] = {}
    for state, group in normalized.items():
        names: list[str] = []
        for index, image in enumerate(group):
            canvas = Image.new("RGBA", (canvas_w, height), (0, 0, 0, 0))
            canvas.alpha_composite(image, ((canvas_w - image.width) // 2, 0))
            name = f"{state}-{index}.webp"
            canvas.save(frames_dir / name, "WEBP", quality=90, method=6)
            names.append(name)
        out_states[state] = names

    manifest = {
        "name": spec.get("name") or source.name,
        "height": height,
        "talk_fps": float(spec.get("talk_fps") or DEFAULT_FPS),
        "states": out_states,
    }
    (target / "avatar.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(prog="build-avatar", description="生成形象包")
    parser.add_argument("source", type=Path, help="源目录（含 avatar.json）")
    parser.add_argument("target", type=Path, help="产出目录（形象包）")
    args = parser.parse_args()
    manifest = build(args.source, args.target)
    total = sum(len(group) for group in manifest["states"].values())
    print(f"已生成 {args.target}：{manifest['name']}，{len(manifest['states'])} 个状态共 {total} 帧")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
