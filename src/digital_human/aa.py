"""PIL 的抗锯齿补丁：形状按 4 倍画再缩回来，文字仍然按原尺寸画。

为什么需要它：PIL 的 `rounded_rectangle` / `ellipse` 是硬边填充，没有抗锯齿。
胶囊、圆形按钮、圆角面板在这种画法下边缘全是台阶——放大看一格一格跳，
在真机上就是"廉价感"的来源。

为什么不整体放大再缩：文字放大再缩必然发虚。所以只把**形状**送进 4 倍画布，
缩回原尺寸后再把**文字**按原尺寸画上去。

为什么一个形状一张小图、而不是整块画布放大 4 倍：整块放大要先分配
`宽×高×16` 的内存（452×867 的面板就是 25MB），鼠标每划过一行重画一次，
光分配和缩放就要 30ms。改成按形状的包围盒来，翻开一本书的勾选只算
那 20×20 的小方块，成本趋近于零。

用法和 `ImageDraw` 一样，收尾调 `finish()`：

    canvas = aa.Canvas((w, h))
    canvas.rounded_rectangle((0, 0, w - 1, h - 1), radius=10, fill=BG)
    canvas.text((12, 12), "标题", font=f, fill=INK)
    image = canvas.finish()
"""

from __future__ import annotations

import math

from PIL import Image, ImageDraw

SS = 4          # 超采样倍数：4×4 = 16 个采样点，边缘 16 级过渡，肉眼已看不出台阶

# 包围盒往外留的余量（逻辑像素）：描边是沿路径居中画的，会探出去半个笔宽；
# 折线的方头端点还会再多探一点。宁可多算两像素，也不要把边切掉。
_MARGIN = 2


class Canvas:
    """记录绘制指令的画笔。形状逐个小图抗锯齿，文字留在原尺寸。"""

    __slots__ = ("_h", "_probe", "_shapes", "_texts", "_w")

    def __init__(self, size: tuple[int, int]) -> None:
        self._w, self._h = int(size[0]), int(size[1])
        self._shapes: list[tuple] = []
        self._texts: list[tuple] = []
        # 量字宽用：1×1 的草图就够，ImageDraw.textlength 不看画布大小
        self._probe = ImageDraw.Draw(Image.new("L", (1, 1)))

    # ---------- 形状（会进 4 倍小图） ----------

    def rounded_rectangle(self, xy, radius=0, fill=None, outline=None, width=1):
        self._shapes.append(("rounded_rectangle", list(xy), radius, fill, outline, width))

    def ellipse(self, xy, fill=None, outline=None, width=1):
        self._shapes.append(("ellipse", list(xy), None, fill, outline, width))

    def rectangle(self, xy, fill=None, outline=None, width=1):
        self._shapes.append(("rectangle", list(xy), None, fill, outline, width))

    def polygon(self, xy, fill=None, outline=None, width=1):
        self._shapes.append(("polygon", _pairs(xy), None, fill, outline, width))

    def line(self, xy, fill=None, width=1):
        self._shapes.append(("line", _pairs(xy), None, fill, None, width))

    # ---------- 文字（留在原尺寸） ----------

    def text(self, xy, text, font=None, fill=None, anchor=None, **kwargs):
        self._texts.append((xy, text, font, fill, anchor, kwargs))

    def textlength(self, text, font=None) -> float:
        return self._probe.textlength(text, font=font)

    # ---------- 收尾 ----------

    def finish(self) -> Image.Image:
        image = Image.new("RGBA", (max(1, self._w), max(1, self._h)), (0, 0, 0, 0))
        for op in self._shapes:
            _paint(image, op)
        if self._texts:
            draw = ImageDraw.Draw(image)
            for xy, text, font, fill, anchor, kwargs in self._texts:
                draw.text(xy, text, font=font, fill=fill, anchor=anchor, **kwargs)
        return image


def _pairs(xy) -> list[tuple[float, float]]:
    """PIL 收两种写法：[(x, y), (x, y)] 或 [x, y, x, y]，统一成前者。"""
    points = list(xy)
    if points and not isinstance(points[0], (tuple, list)):
        points = [(points[i], points[i + 1]) for i in range(0, len(points) - 1, 2)]
    return points


def _bounds(kind: str, xy, width: float) -> tuple[float, float, float, float]:
    if kind in ("rounded_rectangle", "ellipse", "rectangle"):
        x0, y0, x1, y1 = xy
        box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    else:
        xs = [p[0] for p in xy]
        ys = [p[1] for p in xy]
        box = (min(xs), min(ys), max(xs), max(ys))
    grow = _MARGIN + max(0.0, width) / 2
    return (box[0] - grow, box[1] - grow, box[2] + grow, box[3] + grow)


def _paint(image: Image.Image, op: tuple) -> None:
    kind, xy, radius, fill, outline, width = op
    left, top, right, bottom = _bounds(kind, xy, width)
    # 裁到画布内：超出画布的部分本来也不会显示
    x0 = max(0, math.floor(left))
    y0 = max(0, math.floor(top))
    x1 = min(image.width, math.ceil(right) + 1)
    y1 = min(image.height, math.ceil(bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return
    bw, bh = x1 - x0, y1 - y0
    big = Image.new("RGBA", (bw * SS, bh * SS), (0, 0, 0, 0))
    _draw_scaled(ImageDraw.Draw(big), kind, xy, radius, fill, outline, width, x0, y0)
    # 在预乘空间里缩小，否则透明区会把边缘颜色往黑色拖（出现黑边）
    small = big.convert("RGBa").reduce(SS).convert("RGBA")
    image.alpha_composite(small, (x0, y0))


def _draw_scaled(draw, kind, xy, radius, fill, outline, width, ox: int, oy: int) -> None:
    args: dict = {}
    if kind in ("rounded_rectangle", "ellipse", "rectangle"):
        x0, y0, x1, y1 = xy
        args["xy"] = [
            _near(min(x0, x1), ox), _near(min(y0, y1), oy),
            _far(max(x0, x1), ox), _far(max(y0, y1), oy),
        ]
        if kind == "rounded_rectangle":
            args["radius"] = (radius or 0) * SS
    else:
        args["xy"] = [(_mid(x, ox), _mid(y, oy)) for x, y in xy]
    if fill is not None:
        args["fill"] = _alpha(fill)
    if outline is not None:
        args["outline"] = _alpha(outline)
        args["width"] = max(1, round(width * SS))
    elif kind == "line":
        args["width"] = max(1, round(width * SS))
    getattr(draw, kind)(**args)


def _near(value: float, origin: float) -> float:
    """逻辑坐标 → 4 倍小图的起点。"""
    return (value - origin) * SS


def _far(value: float, origin: float) -> float:
    """终点坐标。PIL 的矩形/椭圆框是**闭区间**（含最后一个像素），
    放大后要把这半个像素补回来，否则右/下边会少 3/4 的覆盖度。"""
    return (value - origin) * SS + (SS - 1)


def _mid(value: float, origin: float) -> float:
    """点坐标（折线、多边形）→ 落在 4×4 小方块的中心。"""
    return (value - origin) * SS + (SS - 1) / 2


def _alpha(color):
    """3 元组补满 alpha：同一套配色，有的地方写死了不透明。"""
    return color if len(color) == 4 else (*color, 255)
