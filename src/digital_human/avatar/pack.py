"""形象包：一个文件夹描述一个角色，运行时只认 avatar.json + frames/*.webp。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

MANIFEST = "avatar.json"
FRAMES = "frames"


class AvatarError(RuntimeError):
    pass


@dataclass(frozen=True)
class AvatarPack:
    name: str
    height: int
    talk_fps: float
    states: dict[str, tuple[Image.Image, ...]]
    size: tuple[int, int]
    # 口型字母 -> speaking 里的帧序号。老包不写就没这项，调度端退回"0 张开、1 张闭"。
    mouth: dict[str, int] = field(default_factory=dict)

    def group(self, state: str) -> tuple[str, tuple[Image.Image, ...]]:
        """取某个状态的帧；没有就退回 idle，别再让桌宠空着。"""
        if state in self.states:
            return state, self.states[state]
        return "idle", self.states["idle"]


def read_spec(root: Path) -> dict:
    path = root / MANIFEST
    if not path.exists():
        raise AvatarError(f"形象包缺少 {MANIFEST}：{root}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AvatarError(f"{MANIFEST} 格式不对：{exc}") from exc
    if not isinstance(data, dict):
        raise AvatarError(f"{MANIFEST} 顶层要写成对象")
    return data


def load_pack(root: Path) -> AvatarPack:
    root = Path(root)
    spec = read_spec(root)
    states_spec = spec.get("states")
    if not states_spec:
        raise AvatarError(f"{MANIFEST} 里没有 states")
    if not isinstance(states_spec, dict):
        raise AvatarError(f"{MANIFEST} 里的 states 要写成对象（状态名→图片列表）")

    frames_dir = root / FRAMES
    opened: dict[str, list[Image.Image]] = {}
    for state, files in states_spec.items():
        if not isinstance(files, list) or not files or not all(isinstance(n, str) for n in files):
            raise AvatarError(f"{MANIFEST} 里 {state} 的图片列表写歪了")
        images: list[Image.Image] = []
        for name in files:
            path = frames_dir / name
            if not path.exists():
                raise AvatarError(f"形象包缺少图片：{path}")
            images.append(Image.open(path).convert("RGBA"))
        opened[state] = images

    width = max(image.width for group in opened.values() for image in group)
    height = max(image.height for group in opened.values() for image in group)
    padded: dict[str, tuple[Image.Image, ...]] = {}
    for state, group in opened.items():
        frames = []
        for image in group:
            if image.size == (width, height):
                frames.append(image)
                continue
            canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            canvas.alpha_composite(image, ((width - image.width) // 2, height - image.height))
            frames.append(canvas)
        padded[state] = tuple(frames)

    if "idle" not in padded:
        raise AvatarError(f"{MANIFEST} 里必须有 idle")
    try:
        talk_fps = float(spec.get("talk_fps") or 8)
    except (TypeError, ValueError) as exc:
        raise AvatarError(f"{MANIFEST} 里的 talk_fps 不是数字") from exc

    # canvas 是「屏幕上的逻辑尺寸」，和图片实际分辨率解耦：
    # 素材可以存 2 倍图（476×635）供放大用，逻辑尺寸仍是 238×317。
    canvas = spec.get("canvas")
    try:
        size = (int(canvas[0]), int(canvas[1])) if canvas else (width, height)
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise AvatarError(f"{MANIFEST} 里的 canvas 要写成 [宽, 高]") from exc

    # 口型映射：只认 speaking 里真有的序号，写错了当没写（宁可退回两档，也别崩）
    speaking = padded.get("speaking", ())
    mouth_spec = spec.get("mouth") or {}
    if not isinstance(mouth_spec, dict):
        raise AvatarError(f"{MANIFEST} 里的 mouth 要写成对象（字母→帧序号）")
    mouth: dict[str, int] = {}
    for letter, index in mouth_spec.items():
        try:
            value = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= value < len(speaking):
            mouth[str(letter)] = value

    return AvatarPack(
        name=str(spec.get("name") or root.name),
        height=height,
        talk_fps=max(1.0, talk_fps),
        states=padded,
        size=size,
        mouth=mouth,
    )
