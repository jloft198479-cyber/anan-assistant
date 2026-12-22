"""把人物合成成一帧 BGRA，交给分层窗口。

**这里只画小人。** 状态文字和话筒已经搬到脚下那条独立横条上（`bar.py`），
所以这个模块现在只剩一件事：把当前帧贴到正确的坐标，剩下全是透明。

窗口尺寸固定，缩放只重排缓冲里的坐标，不调用任何窗口 API——所以不存在
"改尺寸→重新合成→露出背景"的空窗期。

人物图层按 (图, 缩放) 缓存，只做一次 resize + 预乘；缓冲每帧只清一次、拷一次。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageFont

GAP = 8          # 人物底部留的空，别让图贴着窗口下沿
# 缓存条数：一张 2× 预乘图 1.2MB（1× 只有 0.3MB）。说话时三档口型来回切，
# 三个帧 × 九个角度 = 27 条，所以给到 20 条、按"谁先来谁先走"淘汰——
# 少了会每帧重转（实测每帧 8ms、14% CPU），多了内存爬上去。
CACHE_MAX = 20


@lru_cache(maxsize=8)
def font(px: int) -> ImageFont.ImageFont:
    """界面统一用它。菜单、卡片、提示都走同一份选字逻辑，别处再抄一遍就会不同步。

    `msyh.ttc` 里第 0 个 face 是「Microsoft YaHei」，第 1 个才是「Microsoft YaHei UI」；
    UI 版笔画更收、字面更小，同样字号看着更轻。整个软件统一用 UI 版。
    """
    for name, index in (
        ("msyh.ttc", 1),          # Microsoft YaHei UI Regular
        ("msyhbd.ttc", 1),        # UI Bold（没有 Regular 时退而求其次）
        ("msyh.ttc", 0),          # 老系统只有非 UI 版
        ("simhei.ttf", 0),
    ):
        try:
            return ImageFont.truetype(f"C:/Windows/Fonts/{name}", px, index=index)
        except OSError:
            continue
    return ImageFont.load_default()


def fit_text(text: str, max_px: int, size_px: int) -> str:
    """按实际字形宽度截到能塞进一行；中文不能按字数猜宽度。"""
    f = font(size_px)
    if f.getlength(text) <= max_px:
        return text
    ellipsis = "…"
    while text and f.getlength(text + ellipsis) > max_px:
        text = text[:-1]
    return text + ellipsis if text else ellipsis


@lru_cache(maxsize=32)
def fit_text_middle(text: str, max_px: int, size_px: int) -> str:
    """长名字中间省略、头尾都露：`2024春三年级…公开课.pptx`。

    结果按 (文字, 宽度, 字号) 缓存：状态条会反复问同一个名字，量宽要循环调用
    二十来次 getlength（长名字 2 毫秒一次），不缓存会把界面线程拖慢。

    课件名的尾巴（`公开课.pptx`）比开头更能让老师一眼认出是哪一份，所以从中间下刀。
    """
    f = font(size_px)
    if f.getlength(text) <= max_px:
        return text
    ellipsis = "…"
    keep = len(text)
    while keep > 2:
        keep -= 1
        head = max(1, keep // 2)
        tail = keep - head
        candidate = text[:head] + ellipsis + text[-tail:]
        if f.getlength(candidate) <= max_px:
            return candidate
    return ellipsis


@dataclass(frozen=True)
class Layout:
    """某一缩放档位下人物放在哪。窗口尺寸不在这里变。"""

    scale: float
    avatar: tuple[int, int]
    avatar_top: int


class Scene:
    def __init__(self, logical: tuple[int, int], max_scale: float, pad: int = 12) -> None:
        self.logical = logical
        self.max_scale = max_scale
        self.pad = pad
        self.width = round(logical[0] * max_scale) + pad * 2
        self.height = round(logical[1] * max_scale) + pad * 2
        self.buf = np.zeros((self.height, self.width, 4), np.uint8)
        # key 用 id(frame) + 缩放 + 角度：Image 定义了 __eq__ 却没有 __hash__，直接当键会报
        # unhashable。顺手存下 frame 引用，既防 id 复用，也不会让 pack 里的图被回收。
        self._sprites: dict[tuple[int, float, float], tuple[Image.Image, np.ndarray]] = {}
        # 缓存只服务「当前缩放」：换缩放就整锅清，省得几种缩放的图同时留着。
        self._owner: float | None = None

    def place(self, scale: float) -> Layout:
        avatar = (
            max(1, round(self.logical[0] * scale)),
            max(1, round(self.logical[1] * scale)),
        )
        avatar_top = self.height - self.pad - avatar[1] - GAP // 2
        return Layout(scale=scale, avatar=avatar, avatar_top=avatar_top)

    def sprite(self, frame: Image.Image, lay: Layout, angle: float = 0.0) -> np.ndarray:
        """人物图层，预乘 BGRA。同一张图、同一档位、同一个角度只算一次。

        `angle` 顺时针为正，**绕底边中点**转——锚点放中心，人像被风吹的纸片；
        放底边才像人在转移重心（标准 §6.2）。

        先在预乘图（PIL 的 `RGBa`）上转再取数组：拿普通 RGBA 插值，半透明的边缘会发黑。
        画布不扩边，所以 0.8° 时底角最多被切掉约 3px——那点边角在袍子下摆，看不出来。
        """
        angle = round(angle / 0.2) * 0.2 if angle else 0.0   # 量化，缓存才命中
        key = (id(frame), lay.scale, angle)
        entry = self._sprites.get(key)
        if entry is not None and entry[0] is frame:
            return entry[1]
        if self._owner != lay.scale:
            # 换缩放：尺寸变了，旧的全废（不按帧清——说话时口型三档来回切，
            # 按帧清等于每帧都重转，实测 8ms/帧）
            self._sprites.clear()
            self._owner = lay.scale
        small = frame if frame.size == lay.avatar else frame.resize(lay.avatar, Image.BILINEAR)
        premul = small.convert("RGBa")       # Pillow 预乘，C 实现，0.4ms
        if angle:
            premul = premul.rotate(
                -angle,                      # PIL 正角度是逆时针，这里要顺时针
                resample=Image.BILINEAR,     # 双三次贵 2.5 倍，肉眼看不出差别
                center=(lay.avatar[0] / 2, lay.avatar[1]),
            )
        src = np.asarray(premul)
        out = np.empty((*src.shape[:2], 4), np.uint8)
        out[:, :, 0] = src[:, :, 2]
        out[:, :, 1] = src[:, :, 1]
        out[:, :, 2] = src[:, :, 0]
        out[:, :, 3] = src[:, :, 3]
        if len(self._sprites) >= CACHE_MAX:
            self._sprites.pop(next(iter(self._sprites)))   # 先来先走
        self._sprites[key] = (frame, out)
        return out

    def _blit(self, src: np.ndarray, x: int, y: int) -> None:
        h, w = src.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + w), min(self.height, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        sx, sy = x0 - x, y0 - y
        shape = (y1 - y0, x1 - x0)
        self.buf[y0:y1, x0:x1] = src[sy:sy + shape[0], sx:sx + shape[1]]

    def render(self, frame: Image.Image, lay: Layout, dy: int = 0,
               angle: float = 0.0) -> np.ndarray:
        self.buf.fill(0)
        sprite = self.sprite(frame, lay, angle)
        self._blit(sprite, (self.width - lay.avatar[0]) // 2, lay.avatar_top + dy)
        return self.buf
