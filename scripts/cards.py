#!/usr/bin/env python3
"""cards.py — render 160x128 status cards for the Divoom MiniToo with Pillow.

Every card is a plain RGB JPEG (baseline) ready for opcode 0x8B. Chinese text uses
Hiragino Sans GB (W6 for headings, W3 for body), which ships with macOS.

  python cards.py --preview out_dir   # write every card as PNG for eyeballing
"""
from __future__ import annotations

import io
import os
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 160, 128
FONT_HEAVY = "/System/Library/Fonts/Hiragino Sans GB.ttc"
HEAVY_INDEX, BODY_INDEX = 2, 0  # W6 / W3
FALLBACKS = ["/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/PingFang.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]

INK = (237, 242, 255)       # near-white
MUTED = (148, 163, 184)     # slate-400
GOLD = (232, 179, 58)       # Hermes accent

THEMES = {  # (background, accent)
    "idle": ((11, 18, 32), GOLD),
    "done": ((5, 46, 22), (74, 222, 128)),
    "attention": ((60, 20, 8), (251, 146, 60)),
    "error": ((69, 10, 10), (248, 113, 113)),
    "long": ((30, 27, 75), (167, 139, 250)),
}

_fonts: dict[tuple[int, int], ImageFont.FreeTypeFont] = {}


def _font(size: int, heavy: bool = False) -> ImageFont.FreeTypeFont:
    key = (size, int(heavy))
    if key in _fonts:
        return _fonts[key]
    idx = HEAVY_INDEX if heavy else BODY_INDEX
    attempts = [(FONT_HEAVY, idx), *[(p, 0) for p in FALLBACKS]]
    for path, index in attempts:
        if not os.path.exists(path):
            continue
        try:
            f = ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
        _fonts[key] = f
        return f
    f = ImageFont.load_default()
    _fonts[key] = f
    return f


def _text(d: ImageDraw.ImageDraw, xy: tuple[int, int], s: str, size: int, fill, heavy: bool = False,
          anchor: str = "mm") -> None:
    d.text(xy, s, font=_font(size, heavy), fill=fill, anchor=anchor)


def _canvas(theme: str) -> tuple[Image.Image, ImageDraw.ImageDraw, tuple, tuple]:
    bg, accent = THEMES[theme]
    im = Image.new("RGB", (W, H), bg)
    return im, ImageDraw.Draw(im), bg, accent


def to_jpeg(im: Image.Image, quality: int = 85) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _fmt_duration(sec: float) -> str:
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec} 秒"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} 分 {s} 秒" if s else f"{m} 分钟"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"


WEEKDAYS = "一二三四五六日"
QUEUE_COLORS = {"working": (96, 165, 250), "attention": (251, 146, 60),
                "attention_timeout": (148, 163, 184), "done": (74, 222, 128), "error": (248, 113, 113)}


def _queue_bar(d: ImageDraw.ImageDraw, tasks: list[str], mine) -> None:
    """Bottom strip: one dot per active task (bright = this card stands for it) + total count."""
    y0 = H - 24
    d.rectangle([0, y0, W, H], fill=(9, 11, 17))
    d.line([0, y0, W, y0], fill=(32, 38, 52))
    mine = set(mine or ())
    x = 14
    for i, st in enumerate(tasks[:7]):
        base = QUEUE_COLORS.get(st, (148, 163, 184))
        col = base if i in mine else tuple(int(c * 0.32) for c in base)
        r = 4 if i in mine else 3
        d.ellipse([x - r, y0 + 12 - r, x + r, y0 + 12 + r], fill=col)
        x += 13
    n = len(tasks)
    label = f"{n} 任务" if n != 1 else "1 任务"
    d.text((W - 8, y0 + 12), label, font=_font(12), fill=MUTED, anchor="rm")


def clock_card(now: datetime, label: str = "空闲") -> Image.Image:
    im, d, bg, accent = _canvas("idle")
    _text(d, (W // 2, 46), now.strftime("%H:%M"), 46, accent, heavy=True)
    _text(d, (W // 2, 88), f"周{WEEKDAYS[now.weekday()]} · {now.month}月{now.day}日", 15, MUTED)
    _pill(d, (8, 108), label, accent, bg)
    return im


def status_card(kind: str, sub: str = "", tasks: list[str] | None = None, mine=()) -> Image.Image:
    """kind: done | attention | error_interrupted | error_failed | attention_timeout
    tasks/mine: the active-task queue for the bottom bar (None = no bar)."""
    titles = {
        "done": "已完成", "attention": "需要你", "error_interrupted": "已中断",
        "error_failed": "出错", "attention_timeout": "未回答",
    }
    theme = {"done": "done", "attention": "attention", "attention_timeout": "attention",
             "error_interrupted": "error", "error_failed": "error"}[kind]
    im, d, bg, accent = _canvas(theme)
    _text(d, (W // 2, 48), titles.get(kind, kind), 38, accent, heavy=True)
    if sub:
        _text(d, (W // 2, 86), sub, 15, MUTED)
    if tasks is not None:
        _queue_bar(d, tasks, mine)
    else:
        d.rectangle([0, H - 4, W, H], fill=accent)   # accent bar at the bottom edge
    return im


def long_task_card(minutes: int, tasks: list[str] | None = None, mine=()) -> Image.Image:
    im, d, bg, accent = _canvas("long")
    _text(d, (W // 2, 44), "仍在工作", 32, accent, heavy=True)
    _text(d, (W // 2, 84), f"已 {minutes} 分钟", 16, MUTED)
    if tasks is not None:
        _queue_bar(d, tasks, mine)
    else:
        d.rectangle([0, H - 4, W, H], fill=accent)
    return im


def message_card(text: str, theme: str = "idle") -> Image.Image:
    """Free-form short status (no task details by convention) pushed via `minitoo.py say`."""
    im, d, bg, accent = _canvas(theme if theme in THEMES else "idle")
    lines = _wrap(text, 18, max_chars=8, max_lines=3)
    n = len(lines)
    for i, line in enumerate(lines):
        y = H // 2 + (i - (n - 1) / 2) * 26
        _text(d, (W // 2, int(y)), line, 18, INK, heavy=(n == 1))
    return im


def _wrap(text: str, size: int, max_chars: int, max_lines: int) -> list[str]:
    text = text.strip()
    lines: list[str] = []
    for raw in text.replace("\r", "").split("\n"):
        raw = raw.strip()
        while raw:
            lines.append(raw[:max_chars])
            raw = raw[max_chars:]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + "…"
    return lines or [""]


def _pill(d: ImageDraw.ImageDraw, xy: tuple[int, int], s: str, fg, bg) -> None:
    f = _font(12)
    x0, y0, x1, y1 = d.textbbox((0, 0), s, font=f, anchor="lt")
    w, h = x1 - x0, y1 - y0
    d.rounded_rectangle([xy[0], xy[1], xy[0] + w + 10, xy[1] + h + 6], radius=3, fill=fg)
    d.text((xy[0] + 5, xy[1] + 3 - y0), s, font=f, fill=bg, anchor="lt")


def working_frames(paths: list[str], label: str = "工作中") -> list[Image.Image]:
    """Hermes pixel-art frames scaled to the panel height on black, with a small 'working' pill."""
    out = []
    for p in paths:
        im = Image.new("RGB", (W, H), (0, 0, 0))
        src = Image.open(p).convert("RGBA")
        scale = min(W / src.width, H / src.height)
        src = src.resize((max(1, round(src.width * scale)), max(1, round(src.height * scale))), Image.LANCZOS)
        im.paste(src, ((W - src.width) // 2, (H - src.height) // 2), src)
        d = ImageDraw.Draw(im)
        _pill(d, (W - 48, 6), label, GOLD, (0, 0, 0))
        out.append(im)
    return out


def thinking_card(text: str = "正在思考", tasks: list[str] | None = None, mine=()) -> Image.Image:
    """Single-frame status card: the state word, centred, plus the queue bar. One JPEG (~2.5 KB,
    ~1 s upload) instead of an animation — the firmware draws its own hourglass while it receives
    a frame, so shorter uploads mean less visual noise."""
    im, d, bg, accent = _canvas("idle")
    _text(d, (W // 2, 52), text, 34, accent, heavy=True)
    if tasks is not None:
        _queue_bar(d, tasks, mine)
    return im


def preview(out_dir: str) -> None:
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    here = Path(__file__).resolve().parent.parent
    cards = {
        "clock": clock_card(datetime.now()),
        "done": status_card("done", f"用时 {_fmt_duration(200)}"),
        "attention": status_card("attention", "等待你确认"),
        "attention_timeout": status_card("attention_timeout", "问题超时"),
        "error_interrupted": status_card("error_interrupted", "可继续对话"),
        "error_failed": status_card("error_failed", "可继续对话"),
        "long": long_task_card(20),
        "message": message_card("已发邮件"),
    }
    for name, im in list(cards.items()) + [("think", thinking_card()), ("work", thinking_card("正在工作"))]:
        im.save(os.path.join(out_dir, f"{name}.png"))
    frames = working_frames([str(here / "assets" / "hermes" / f"f{i}.png") for i in range(8)])
    for i, im in enumerate(frames):
        im.save(os.path.join(out_dir, f"work{i}.png"))
    print(f"wrote {len(cards) + len(frames) + 4} previews to {out_dir}")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--preview":
        preview(sys.argv[2])
    else:
        print(__doc__)
