#!/usr/bin/env python3
"""Ikona BananYT: czerwony przycisk nagrywania i banan obok."""
from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([30, 30, S - 30, S - 30], radius=210, fill=(13, 16, 38, 255),
                    outline=(255, 210, 31, 255), width=22)
# czerwony okrąg nagrywania z białym play
d.ellipse([110, 200, 630, 720], fill=(255, 46, 77, 255), outline=(255, 255, 255, 255), width=18)
d.polygon([(290, 320), (290, 600), (520, 460)], fill=(255, 255, 255, 255))
# banan: żółty sierp wycięty z koła (maska, żeby nie zasłaniał play)
banana = Image.new("RGBA", (S, S), (0, 0, 0, 0))
bd = ImageDraw.Draw(banana)
bd.ellipse([400, 240, 970, 800], fill=(255, 210, 31, 255))
bd.ellipse([525, 150, 1045, 670], fill=(0, 0, 0, 0))
img.alpha_composite(banana)
d = ImageDraw.Draw(img)
# ogonek banana przy górnym końcu sierpa
d.polygon([(520, 300), (585, 215), (640, 245), (575, 345)], fill=(46, 160, 67, 255))
img.save("bananyt.png")
img.save("bananyt.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                               (64, 64), (128, 128), (256, 256)])
print("bananyt.png + bananyt.ico OK")
