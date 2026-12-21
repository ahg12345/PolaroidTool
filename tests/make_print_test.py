# -*- coding: utf-8 -*-
"""Создаёт цветовой тест-объект для проверки печати L8050/L3210."""
from pathlib import Path

from PIL import Image, ImageCms, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "print_test"
OUT.mkdir(exist_ok=True)

SIZE = 3000
image = Image.new("RGB", (SIZE, SIZE), (205, 202, 196))
draw = ImageDraw.Draw(image)


def font(size, bold=False):
    name = "arialbd.ttf" if bold else "arial.ttf"
    path = Path(r"C:\Windows\Fonts") / name
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size)


draw.rectangle((0, 0, SIZE, 380), fill=(28, 29, 32))
draw.text((150, 80), "POLAROID TOOL · ТЕСТ ПЕЧАТИ", font=font(118, True),
          fill=(248, 246, 238))
draw.text((150, 245), "20.12.2026 · L8050 / L3210 · sRGB",
          font=font(62), fill=(215, 212, 204))

# Цветные и нейтральные поля.
colors = [
    (235, 235, 235), (128, 128, 128), (45, 45, 45), (0, 0, 0),
    (220, 45, 45), (55, 175, 75), (45, 90, 215), (0, 195, 220),
    (215, 55, 185), (240, 210, 55), (245, 172, 135), (155, 95, 65),
    (100, 150, 235), (215, 230, 190), (150, 70, 165), (25, 120, 130),
]
left, top, cell, gap = 150, 520, 300, 30
for index, color in enumerate(colors):
    row, col = divmod(index, 4)
    x = left + col * (cell + gap)
    y = top + row * (cell + gap)
    draw.rounded_rectangle((x, y, x + cell, y + cell), 26, fill=color)
    # Подписи значений RGB мелким шрифтом на контрастной плашке.
    fg = (20, 20, 20) if sum(color) > 420 else (245, 245, 245)
    draw.text((x + 18, y + 246), f"{color[0]} {color[1]} {color[2]}",
              font=font(32), fill=fg)

# Плавные градиенты.
bar_y, bar_h = 1900, 260
for x in range(120, SIZE - 120):
    t = (x - 120) / (SIZE - 240)
    level = round(255 * (1 - t))
    draw.line((x, bar_y, x, bar_y + bar_h), fill=(level, level, level))
    r = round(255 * (1 - abs(2 * t - 1)))
    b = round(255 * min(1.0, 2 * (1 - t)))
    draw.line((x, bar_y + bar_h + 40, x, bar_y + bar_h + 160),
              fill=(r, 100, b))

# Чёткие линии и мишень по центру — проверка резкости и масштаба.
for y in range(2380, 2640, 20):
    draw.rectangle((150, y, 820, y + 9), fill=(20, 20, 24))
for x in range(900, 1520, 20):
    draw.line((x, 2390, x, 2635), fill=(20, 20, 24), width=10)
cx, cy = 2280, 2510
draw.ellipse((cx - 150, cy - 150, cx + 150, cy + 150), outline=(20, 20, 24),
             width=14)
draw.line((cx - 190, cy, cx + 190, cy), fill=(20, 20, 24), width=10)
draw.line((cx, cy - 190, cx, cy + 190), fill=(20, 20, 24), width=10)
draw.text((150, 2770), "Проверьте: поля · резкость · оттенок кожи · серый клин",
          font=font(62, True), fill=(30, 30, 34))

# Небольшие метки в углах помогают увидеть перекос/обрезку.
for x, y in ((60, 60), (SIZE - 120, 60), (60, SIZE - 120),
             (SIZE - 120, SIZE - 120)):
    draw.rectangle((x, y, x + 60, y + 60), fill=(250, 245, 235))

srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
path = OUT / "test_target_srgb.jpg"
image.save(path, quality=96, subsampling=0, icc_profile=srgb)
print(path)
