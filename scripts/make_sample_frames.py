#!/usr/bin/env python3
"""make_sample_frames.py — generate 3 test frames (160x128) for `minitoo.py animate` without any assets.

Usage: python make_sample_frames.py [out_dir]   -> out_dir/sample_0.png .. sample_2.png (needs Pillow)
"""
import os
import sys

from PIL import Image, ImageDraw


def main() -> None:
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    colors = [(220, 60, 60), (60, 200, 90), (70, 120, 230)]
    for i, c in enumerate(colors):
        im = Image.new("RGB", (160, 128), (0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle([8, 8, 151, 119], outline=c, width=4)
        d.text((60, 56), f"{i + 1}/3", fill=c)
        p = os.path.join(out, f"sample_{i}.png")
        im.save(p)
        print(p)


if __name__ == "__main__":
    main()
