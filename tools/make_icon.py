# -*- coding: utf-8 -*-
"""Рисует иконку Polaroid Tool (ICO + PNG) без внешних ассетов."""
from PIL import Image, ImageDraw
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets"
OUT.mkdir(exist_ok=True)
S = 1024
image = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(image)
d.rounded_rectangle((36, 36, S - 36, S - 36), 210, fill=(25, 35, 65, 255))
d.rounded_rectangle((56, 56, S - 56, S - 56), 190,
                    outline=(255, 255, 255, 45), width=18)
# Polaroid card with soft shadow
d.rounded_rectangle((205, 150, 825, 870), 46, fill=(10, 16, 35, 90))
d.rounded_rectangle((190, 132, 810, 852), 42, fill=(250, 249, 245, 255))
# Rainbow photo area
d.rounded_rectangle((238, 180, 762, 704), 20, fill=(24, 28, 45, 255))
colors = [(255, 91, 91), (255, 164, 68), (255, 224, 88),
          (88, 210, 160), (86, 160, 255), (168, 108, 255)]
for i, color in enumerate(colors):
    x0 = 268 + i * 78
    d.rounded_rectangle((x0, 220, x0 + 70, 650), 16, fill=color)
d.ellipse((500, 255, 690, 445), fill=(255, 250, 235, 255))
# Lens glint / bottom stripe
d.rounded_rectangle((240, 752, 604, 778), 13, fill=(40, 44, 61, 155))
d.rounded_rectangle((650, 752, 762, 778), 13, fill=(172, 190, 230, 170))
image.resize((256, 256), Image.Resampling.LANCZOS).save(OUT / "icon_256.png")
image.save(OUT / "polaroid_tool.ico",
           sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                  (128, 128), (256, 256)])
print(OUT / "polaroid_tool.ico")
