from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fixtures" / "demo_lesson"

SLIDES = [
    (
        "极限：从无限接近说起",
        [
            "这节课只回答一个问题：什么叫“无限接近”。",
            "极限描述的是变化趋势，不是某一点的具体取值。",
            "先看图像，再记符号，最后做两道小题。",
        ],
    ),
    (
        "直观定义",
        [
            "当自变量 x 无限接近 a 时，函数值 f(x) 无限接近一个确定的数 L。",
            "这个 L 就叫 x 趋于 a 时 f(x) 的极限，记作 lim f(x) = L。",
            "注意：x 可以无限靠近 a，但不一定等于 a。",
        ],
    ),
    (
        "左极限与右极限",
        [
            "从左侧靠近得到的数叫左极限，从右侧靠近得到的数叫右极限。",
            "左右极限都存在且相等，极限才存在。",
            "只要两边不相等，极限就不存在。",
        ],
    ),
    (
        "无穷小与无穷大",
        [
            "极限为 0 的量叫无穷小，它不是很小的固定数。",
            "绝对值无限增大的量叫无穷大，它是一个变化趋势。",
            "无穷小乘以有界量，仍然是无穷小。",
        ],
    ),
    (
        "极限的四则运算",
        [
            "如果两个极限都存在，那么和、差、积的极限等于极限的和、差、积。",
            "商的极限要注意分母的极限不能为 0。",
            "遇到 0 比 0，先化简或约分，再求极限。",
        ],
    ),
    (
        "两个重要极限",
        [
            "第一个：当 x 趋于 0 时，sin x 除以 x 的极限等于 1。",
            "第二个：当 x 趋于无穷时，1 加 1/x 的 x 次方的极限等于 e。",
            "这两个结论在求导和复利问题里都会反复出现。",
        ],
    ),
    (
        "例题：约分再代入",
        [
            "求 x 趋于 2 时，(x² - 4) 除以 (x - 2) 的极限。",
            "直接把 x 等于 2 代入会得到 0 比 0，不能直接算。",
            "把分子分解成 (x - 2)(x + 2)，约掉公因子，结果是 4。",
        ],
    ),
    (
        "课堂小结",
        [
            "极限看的是趋势，不是点值。",
            "左右极限相等，极限才存在。",
            "先化简再代入，遇到 0 比 0 不要急着下结论。",
        ],
    ),
]

SUPPLEMENT = (
    "常见错误提醒",
    [
        "错误一：把极限值直接当成函数在这一点的取值。",
        "错误二：只算了一侧的极限，就判断极限存在。",
        "错误三：遇到 0 比 0 直接写 0，忘记先化简。",
    ],
)


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        Path("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/simsun.ttc"),
    ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default(size=size)


def wrap(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if font.getlength(candidate) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines


def draw_page(title: str, body: list[str], page: int, total: int) -> Image.Image:
    width, height = 1600, 900
    image = Image.new("RGB", (width, height), "#fbfaf7")
    draw = ImageDraw.Draw(image)
    title_font = load_font(56, bold=True)
    body_font = load_font(31)
    small_font = load_font(19)
    label_font = load_font(22)

    draw.ellipse((1240, -220, 1780, 320), fill="#e7f6f2")
    draw.ellipse((1390, 60, 1490, 160), fill="#bfe9df")

    draw.text((110, 64), "高等数学 · 极限", font=label_font, fill="#5c8f86")
    draw.text((110, 112), title, font=title_font, fill="#17202c")
    draw.rounded_rectangle((112, 205, 268, 211), radius=3, fill="#2fb9a6")

    y = 268
    for line in body:
        draw.ellipse((116, y + 16, 128, y + 28), fill="#2fb9a6")
        for piece in wrap(line, body_font, 1300):
            draw.text((152, y), piece, font=body_font, fill="#2a3442")
            y += 54
        y += 22

    draw.text((110, 812), "数字人课堂 · 示例课件", font=small_font, fill="#9aa6b2")
    draw.text((1450, 812), f"{page} / {total}", font=small_font, fill="#9aa6b2")
    return image


def build_pdf(pages: list[tuple[str, list[str]]], path: Path) -> None:
    images = [draw_page(title, body, index + 1, len(pages)) for index, (title, body) in enumerate(pages)]
    images[0].save(path, save_all=True, append_images=images[1:], resolution=150.0)


def build_pptx(pages: list[tuple[str, list[str]]], path: Path) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    layout = prs.slide_layouts[5]
    for title, body in pages:
        slide = prs.slides.add_slide(layout)
        title_shape = slide.shapes.title
        title_shape.left = Inches(0.9)
        title_shape.top = Inches(0.7)
        title_shape.width = Inches(11.6)
        title_shape.height = Inches(1.1)
        title_shape.text = title
        title_shape.text_frame.paragraphs[0].font.size = Pt(38)
        title_shape.text_frame.paragraphs[0].font.bold = True
        title_shape.text_frame.paragraphs[0].font.name = "Microsoft YaHei"
        body_box = slide.shapes.add_textbox(Inches(1.1), Inches(2.1), Inches(11), Inches(4.4))
        body_frame = body_box.text_frame
        body_frame.word_wrap = True
        for index, line in enumerate(body):
            paragraph = body_frame.paragraphs[0] if index == 0 else body_frame.add_paragraph()
            paragraph.text = "· " + line
            paragraph.font.size = Pt(22)
            paragraph.font.name = "Microsoft YaHei"
            paragraph.space_after = Pt(14)
    prs.core_properties.title = "函数的极限"
    prs.core_properties.author = "数字人课堂"
    prs.save(path)


def build_markdown(path: Path) -> None:
    title, lines = SUPPLEMENT
    content = ["# " + title, ""]
    content.extend("- " + line for line in lines)
    path.write_text("\n".join(content) + "\n", encoding="utf-8")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    build_pdf(SLIDES, OUT / "函数的极限.pdf")
    build_pptx(SLIDES, OUT / "函数的极限.pptx")
    build_markdown(OUT / "常见错误提醒.md")
    print(f"demo lesson written to {OUT}")


if __name__ == "__main__":
    main()
