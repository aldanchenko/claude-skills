#!/usr/bin/env python3
"""Device mockups for social posts: screen recordings and screenshots framed in a
drawn iPhone, Android phone, MacBook or macOS window, on a background matched to
the content, with smooth camera zooms. Renders MP4 (up to 4K, 60 fps) or PNG.

The screen content is never redrawn: frames are decoded by ffmpeg and pasted
pixel-exact into a frame drawn with Pillow, so UI text stays real.

  mockup.py inspect SRC [--trim A B]      facts, activity (zoom candidates, idle
                                          stretches), contact sheet with a 0..1 grid
  mockup.py frame SRC --t 3.2             one frame with a grid, to read focus points
  mockup.py render SPEC.json [--draft] [--still T[,T…]] [--out PATH]
  mockup.py quick SRC [SRC…] --out demo.mp4 [--format reel] [--bg auto] [--zoom auto]
                                          writes demo.json next to the output and renders it

Spec (JSON, `//` comment lines allowed; paths relative to the spec file):
{
  "out": "demo.mp4",                 // .mp4 renders video, .png a still
  "format": "reel",                  // reel|story 1080x1920, post 1080x1350, square, landscape, or "WxH"
  "scale": 1,                        // 2 = 2160x3840 (4K)
  "fps": 60,
  "background": "auto",              // auto | auto-dark | auto-light | blur | "#hex" | "#hex,#hex[,#hex]" | image path
  "layout": "auto",                  // auto | row | column | overlap
  "devices": [{"src": "rec.mov", "type": "iphone", "color": "black", "trim": [1.0, 12.5],
               "speed": 1, "intro": "rise", "delay": 0}],
  "zooms": [{"start": 2.0, "end": 5.0, "zoom": 1.8, "device": 0, "focus": [0.5, 0.78]}],
  "title": {"text": "Hook text", "until": 2.5},
  "audio": "auto"
}
"""

from __future__ import annotations

import argparse
import colorsys
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
except ImportError as exc:  # pragma: no cover
    sys.exit(f"mockup.py needs numpy and Pillow: python3 -m pip install numpy Pillow ({exc})")

Image.MAX_IMAGE_PIXELS = None

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".webm", ".mkv", ".avi", ".gif"}
FORMATS = {
    "reel": (1080, 1920), "story": (1080, 1920), "post": (1080, 1350),
    "square": (1080, 1080), "landscape": (1920, 1080),
}
PHONES = {"iphone", "android"}
TYPES = PHONES | {"macbook", "window"}
SS = 3                      # supersampling factor for drawn shapes (antialiasing)
MAX_MASTER_PX = 34_000_000  # cap on the internal canvas (pixels)

# Relative physical body heights, used when one layout mixes device types.
PHYS_H = {"iphone": 1.0, "android": 1.0, "macbook": 1.45, "window": 1.3}

# Phone frame colors: (frame, highlight rim).
PHONE_COLORS = {
    "black": ((50, 50, 53), (118, 118, 124)),
    "natural": ((168, 162, 153), (220, 216, 208)),
    "white": ((216, 216, 212), (247, 247, 244)),
    "desert": ((190, 163, 133), (232, 212, 188)),
    "blue": ((50, 62, 80), (108, 124, 148)),
    "silver": ((204, 205, 208), (240, 240, 242)),
}
# MacBook colors: (lid rim, base, top deck).
MAC_COLORS = {
    "space-black": ((40, 41, 44), (58, 59, 63), (92, 93, 98)),
    "silver": ((186, 187, 190), (205, 206, 209), (229, 230, 232)),
}

FONT_PATHS = [
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


class SpecError(Exception):
    pass


# ----------------------------------------------------------------- utilities

def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def run(cmd: list[str]) -> bytes:
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip().splitlines()
        raise SpecError(f"{Path(cmd[0]).name} failed: {' | '.join(err[-3:])}")
    return r.stdout


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def hex_rgb(s: str) -> tuple[int, int, int]:
    s = s.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        raise SpecError(f"not a color: #{s}")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def mix(a, b, t: float) -> tuple[int, int, int]:
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))  # type: ignore[return-value]


def hsl(h: float, s: float, l: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, clamp(l, 0, 1), clamp(s, 0, 1))
    return (round(r * 255), round(g * 255), round(b * 255))


def luminance(rgb) -> float:
    def ch(c: float) -> float:
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def ease_in_out(p: float) -> float:
    p = clamp(p, 0, 1)
    return 4 * p ** 3 if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2


def ease_out(p: float) -> float:
    return 1 - (1 - clamp(p, 0, 1)) ** 3


EASES = {"smooth": ease_in_out, "linear": lambda p: clamp(p, 0, 1), "out": ease_out,
         "in": lambda p: clamp(p, 0, 1) ** 3}


FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"
WEIGHTS = {"light": 300, "regular": 400, "medium": 500, "semibold": 600, "bold": 700,
           "extrabold": 800, "heavy": 850, "black": 900}


def font(size: int, weight="Bold", family: str | None = None) -> ImageFont.FreeTypeFont:
    """family: a bundled font (Manrope, Geologica, Unbounded, GolosText, Onest), a .ttf
    path, or None for the system SF. weight: a name (Bold, Semibold…) or a number."""
    paths = FONT_PATHS
    if family:
        cand = Path(family).expanduser()
        if not cand.exists():
            cand = FONTS_DIR / f"{family.replace(' ', '')}.ttf"
        if not cand.exists():
            raise SpecError(f"font {family!r}: not a bundled font ({', '.join(sorted(x.stem for x in FONTS_DIR.glob('*.ttf')))}) or a file")
        paths = [str(cand)]
    for path in paths:
        if not os.path.exists(path):
            continue
        f = ImageFont.truetype(path, size)
        wght = weight if isinstance(weight, (int, float)) else WEIGHTS.get(str(weight).lower())
        try:   # weight by number, optical size matched to the pixel size (display cuts for titles)
            vals = []
            for ax in f.get_variation_axes():
                name = (ax["name"].decode() if isinstance(ax["name"], bytes) else ax["name"]).lower()
                if name == "weight" and wght:
                    vals.append(clamp(wght, ax["minimum"], ax["maximum"]))
                elif name.startswith("optical"):
                    vals.append(clamp(size, ax["minimum"], ax["maximum"]))
                else:
                    vals.append(ax.get("default", ax["minimum"]))
            f.set_variation_by_axes(vals)
        except Exception:
            pass
        return f
    return ImageFont.load_default(size)


def load_spec(path: Path) -> dict:
    text = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("//"))
    try:
        spec = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecError(f"{path.name}: invalid JSON ({exc})")
    if not isinstance(spec, dict):
        raise SpecError(f"{path.name}: the spec must be a JSON object")
    return spec


def parse_format(fmt) -> tuple[int, int]:
    if isinstance(fmt, str) and fmt in FORMATS:
        return FORMATS[fmt]
    m = re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", str(fmt))
    if not m:
        raise SpecError(f"format {fmt!r}: use {', '.join(FORMATS)} or WxH")
    return int(m.group(1)), int(m.group(2))


# --------------------------------------------------------------------- media

def probe(path: Path) -> tuple[float, bool, float]:
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "format=duration:stream=codec_type,avg_frame_rate", "-of", "json", str(path)])
    j = json.loads(out)
    streams = j.get("streams", [])
    dur = float(j.get("format", {}).get("duration") or 0)
    fps = 0.0
    for s in streams:
        if s.get("codec_type") == "video":
            num, _, den = (s.get("avg_frame_rate") or "0/1").partition("/")
            try:
                fps = float(num) / float(den or 1)
            except (ValueError, ZeroDivisionError):
                fps = 0.0
            break
    return dur, any(s.get("codec_type") == "audio" for s in streams), fps


def grab(path: Path, t: float) -> Image.Image:
    out = run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
               "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"])
    if not out:
        raise SpecError(f"{path.name}: no frame at {t:.2f}s")
    return Image.open(io.BytesIO(out)).convert("RGB")


class Source:
    def __init__(self, path: Path, trim=None, speed: float = 1.0):
        if not path.exists():
            raise SpecError(f"source not found: {path}")
        self.path = path
        self.speed = float(speed)
        if self.speed <= 0:
            raise SpecError(f"{path.name}: speed must be > 0")
        self.video = path.suffix.lower() in VIDEO_EXT
        self.has_audio = False
        self.fps = 0.0
        if self.video:
            dur, self.has_audio, self.fps = probe(path)
            if dur <= 0:
                raise SpecError(f"{path.name}: can't read the duration")
            a, b = 0.0, dur
            if trim:
                if not isinstance(trim, (list, tuple)) or len(trim) != 2:
                    raise SpecError(f"{path.name}: trim is [start, end] in seconds (end may be null)")
                a = float(trim[0] or 0)
                b = dur if trim[1] is None else min(float(trim[1]), dur)
            if not 0 <= a < b:
                raise SpecError(f"{path.name}: bad trim {trim} (duration {dur:.2f}s)")
            self.t0, self.t1 = a, b
            self.length = (b - a) / self.speed
            self.first = grab(path, a)
        else:
            self.first = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
            self.t0 = self.t1 = 0.0
            self.length = 0.0
        self.size = self.first.size

    def frame_at(self, t_local: float) -> Image.Image:
        """Frame shown t_local output-seconds after this source started playing."""
        if not self.video:
            return self.first
        st = self.t0 + max(0.0, t_local) * self.speed
        st = min(st, max(self.t0, self.t1 - 0.06))
        try:
            return grab(self.path, st)
        except SpecError:
            return self.first


class Reader:
    """Streams a video's frames at the output fps and the exact paste size."""

    def __init__(self, src: Source, size: tuple[int, int], fps: float):
        self.size = size
        self.nbytes = size[0] * size[1] * 3
        self.last: Image.Image | None = None
        self.count = 0
        vf = (f"setpts=(PTS-STARTPTS)/{src.speed:g},fps={fps:g},"
              f"scale={size[0]}:{size[1]}:flags=lanczos,format=rgb24")
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{src.t0:.3f}", "-t", f"{src.t1 - src.t0:.3f}",
               "-i", str(src.path), "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.proc: subprocess.Popen | None = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def next(self) -> Image.Image | None:
        if self.proc is not None:
            buf = self.proc.stdout.read(self.nbytes)
            if len(buf) == self.nbytes:
                self.last = Image.frombuffer("RGB", self.size, buf, "raw", "RGB", 0, 1)
                self.count += 1
            else:
                self.close()
        return self.last

    def close(self) -> None:
        if self.proc is not None:
            self.proc.stdout.close()
            self.proc.wait()
            self.proc = None


# ------------------------------------------------------------------- drawing

class Canvas:
    """Draws at SS x and reduces, so every curve comes out antialiased.
    Boxes are (x0, y0, x1, y1) in final pixels, x1/y1 exclusive."""

    def __init__(self, w: int, h: int, mode: str = "RGBA", fill=(0, 0, 0, 0)):
        self.img = Image.new(mode, (w * SS, h * SS), fill)
        self.d = ImageDraw.Draw(self.img)

    @staticmethod
    def _box(box):
        x0, y0, x1, y1 = box
        return (round(x0 * SS), round(y0 * SS), round(x1 * SS) - 1, round(y1 * SS) - 1)

    def rrect(self, box, r: float, fill=None, outline=None, width: float = 1) -> None:
        x0, y0, x1, y1 = box
        r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
        self.d.rounded_rectangle(self._box(box), radius=round(r * SS), fill=fill, outline=outline,
                                 width=max(1, round(width * SS)))

    def rect(self, box, fill) -> None:
        self.d.rectangle(self._box(box), fill=fill)

    def ellipse(self, box, fill) -> None:
        self.d.ellipse(self._box(box), fill=fill)

    def done(self) -> Image.Image:
        return self.img.reduce(SS)


def corner_mask(w: int, h: int, radii) -> Image.Image:
    """L mask of a w x h rectangle with per-corner radii (tl, tr, br, bl)."""
    W, H = w * SS, h * SS
    m = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(m)
    cap = min(w, h) / 3
    for corner, r in zip(("tl", "tr", "br", "bl"), radii):
        r = round(min(r, cap) * SS)
        if r <= 0:
            continue
        x0 = 0 if corner in ("tl", "bl") else W - r
        y0 = 0 if corner in ("tl", "tr") else H - r
        d.rectangle((x0, y0, x0 + r - 1, y0 + r - 1), fill=0)
        ex = 0 if corner in ("tl", "bl") else W - 2 * r
        ey = 0 if corner in ("tl", "tr") else H - 2 * r
        d.ellipse((ex, ey, ex + 2 * r - 1, ey + 2 * r - 1), fill=255)
    return m.reduce(SS)


def make_shadow(alpha: Image.Image, layers) -> tuple[Image.Image, tuple[int, int]]:
    """Soft shadow from an alpha mask. layers: [(blur_px, opacity, dy_px)]."""
    pad = int(max(b * 2.6 + abs(dy) for b, _, dy in layers)) + 4
    W, H = alpha.size[0] + 2 * pad, alpha.size[1] + 2 * pad
    acc = np.zeros((H, W), np.float32)
    for blur, opacity, dy in layers:
        q = int(clamp(blur // 5, 1, 6))
        small = Image.new("L", (math.ceil(W / q), math.ceil(H / q)), 0)
        a = alpha if q == 1 else alpha.resize((max(1, alpha.size[0] // q), max(1, alpha.size[1] // q)), Image.BOX)
        small.paste(a, (pad // q, (pad + round(dy)) // q))
        if blur > 0:
            small = small.filter(ImageFilter.GaussianBlur(blur / q))
        if q > 1:
            small = small.resize((small.size[0] * q, small.size[1] * q), Image.BICUBIC)
        x = np.asarray(small, np.float32)[:H, :W] / 255.0 * opacity
        acc = 1 - (1 - acc) * (1 - x)
    a8 = Image.fromarray(np.clip(acc * 255 + 0.5, 0, 255).astype(np.uint8), "L")
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh.putalpha(a8)
    return sh, (-pad, -pad)


def ring_strips(img: Image.Image, t: int) -> list[tuple[Image.Image, tuple[int, int]]]:
    """Split an overlay that only draws near the edges into 4 strips (faster pastes)."""
    w, h = img.size
    t = min(t, w // 2, h // 2)
    boxes = [(0, 0, w, t), (0, h - t, w, h), (0, t, t, h - t), (w - t, t, w, h - t)]
    return [(img.crop(b), (b[0], b[1])) for b in boxes if b[2] > b[0] and b[3] > b[1]]


def rotation(yaw: float, pitch: float, roll: float) -> np.ndarray:
    """3x3 rotation for degrees. Axes: x right, y down, z toward the viewer.
    yaw > 0 turns the right edge away, pitch > 0 leans the top away, roll > 0 is clockwise."""
    a, b, c = (math.radians(v) for v in (yaw, pitch, roll))
    ry = np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
    rx = np.array([[1, 0, 0], [0, math.cos(b), -math.sin(b)], [0, math.sin(b), math.cos(b)]])
    rz = np.array([[math.cos(c), -math.sin(c), 0], [math.sin(c), math.cos(c), 0], [0, 0, 1]])
    return rz @ rx @ ry


def homography(src, dst) -> tuple:
    """PIL PERSPECTIVE coefficients mapping output points dst back to input points src (4 each)."""
    A, b = [], []
    for (x, y), (X, Y) in zip(src, dst):
        A.append([X, Y, 1, 0, 0, 0, -x * X, -x * Y])
        b.append(x)
        A.append([0, 0, 0, X, Y, 1, -y * X, -y * Y])
        b.append(y)
    return tuple(np.linalg.solve(np.array(A, np.float64), np.array(b, np.float64)))


@dataclass
class Geo:
    body: Image.Image                 # RGBA frame; the screen area is opaque black
    screen: tuple[int, int]           # content offset within the body
    size: tuple[int, int]             # content size
    mask: Image.Image                 # L, content corners
    overlays: list                    # [(RGBA, (x, y) within body)] drawn over the content
    shadow: Image.Image
    shadow_off: tuple[int, int]


def phone_numbers(sw: int, sh: int, kind: str) -> dict:
    bz, fr, r, bt = {"iphone": (0.030, 0.015, 0.128, 0.010),
                     "android": (0.026, 0.013, 0.085, 0.010)}[kind]
    n = dict(bz=max(2, round(bz * sw)), fr=max(2, round(fr * sw)), r=round(r * sw), bt=max(2, round(bt * sw)))
    n["pw"] = sw + 2 * (n["bz"] + n["fr"])
    n["ph"] = sh + 2 * (n["bz"] + n["fr"])
    n["W"], n["H"] = n["pw"] + 2 * n["bt"], n["ph"]
    n["sx"], n["sy"] = n["bt"] + n["fr"] + n["bz"], n["fr"] + n["bz"]
    return n


def build_phone(sw: int, sh: int, kind: str, color, opts: dict) -> Geo:
    base, hl = color
    n = phone_numbers(sw, sh, kind)
    bz, fr, r, bt, pw, ph, W, H = (n[k] for k in ("bz", "fr", "r", "bt", "pw", "ph", "W", "H"))
    c = Canvas(W, H, fill=base + (0,))
    btn = mix(base, (0, 0, 0), 0.22)

    def button(side: str, y: float, hh: float) -> None:
        y0, y1 = round(y * ph), round((y + hh) * ph)
        box = (0, y0, bt + fr, y1) if side == "L" else (W - bt - fr, y0, W, y1)
        c.rrect(box, bt * 0.9, fill=btn + (255,))

    if kind == "iphone":
        for side, y, hh in (("L", 0.175, 0.042), ("L", 0.245, 0.075), ("L", 0.335, 0.075),
                            ("R", 0.27, 0.11), ("R", 0.56, 0.058)):
            button(side, y, hh)
    else:
        for side, y, hh in (("R", 0.215, 0.075), ("R", 0.32, 0.13)):
            button(side, y, hh)
    R = r + bz + fr
    c.rrect((bt, 0, bt + pw, ph), R, fill=base + (255,))
    ins = max(1.0, fr * 0.28)
    c.rrect((bt + ins, ins, bt + pw - ins, ph - ins), R - ins, outline=hl + (255,), width=max(1.0, fr * 0.2))
    c.rrect((bt + fr, fr, bt + pw - fr, ph - fr), r + bz, fill=(6, 6, 8, 255))
    body = c.done()
    sx, sy = n["sx"], n["sy"]
    overlays = []
    if kind == "iphone" and opts.get("island", True):
        iw, ih, iy = round(0.312 * sw), round(0.092 * sw), round(0.026 * sw)
        o = Canvas(iw, ih)
        o.rrect((0, 0, iw, ih), ih / 2, fill=(3, 3, 5, 255))
        overlays.append((o.done(), (sx + (sw - iw) // 2, sy + iy)))
    elif kind == "android" and opts.get("camera", True):
        dd, cy = round(0.032 * sw), round(0.034 * sw)
        o = Canvas(dd, dd)
        o.ellipse((0, 0, dd, dd), fill=(3, 3, 5, 255))
        overlays.append((o.done(), (sx + (sw - dd) // 2, sy + cy - dd // 2)))
    shadow, off = make_shadow(body.getchannel("A"), [(0.055 * H, 0.42, 0.03 * H), (0.010 * H, 0.30, 0.005 * H)])
    return Geo(body, (sx, sy), (sw, sh), corner_mask(sw, sh, (r, r, r, r)), overlays, shadow, off)


def mac_numbers(sw: int, sh: int) -> dict:
    n = dict(side=round(0.021 * sw), top=round(0.031 * sw), chin=round(0.033 * sw), rim=max(2, round(0.0035 * sw)))
    n["lw"] = sw + 2 * (n["side"] + n["rim"])
    n["lh"] = sh + n["top"] + n["chin"] + 2 * n["rim"]
    n["hinge"] = max(2, round(0.007 * sw))
    n["bh"] = max(6, round(0.034 * sw))
    n["W"] = round(n["lw"] * 1.10)
    n["H"] = n["lh"] + n["hinge"] + n["bh"]
    n["lx"] = (n["W"] - n["lw"]) // 2
    n["sx"], n["sy"] = n["lx"] + n["rim"] + n["side"], n["rim"] + n["top"]
    return n


def build_macbook(sw: int, sh: int, color, opts: dict) -> Geo:
    rim_c, base_c, deck_c = color
    n = mac_numbers(sw, sh)
    lw, lh, lx, rim, W, H, hinge, bh = (n[k] for k in ("lw", "lh", "lx", "rim", "W", "H", "hinge", "bh"))
    c = Canvas(W, H, fill=base_c + (0,))
    R = 0.024 * sw
    c.rrect((lx, 0, lx + lw, lh), R, fill=rim_c + (255,))
    c.rrect((lx + rim, rim, lx + lw - rim, lh - rim), R - rim, fill=(8, 8, 10, 255))
    c.rect((lx + lw * 0.05, lh, lx + lw * 0.95, lh + hinge), fill=mix(rim_c, (0, 0, 0), 0.5) + (255,))
    y0 = lh + hinge
    rb, rs = bh * 0.55, max(1.0, bh * 0.12)
    deck = max(2, round(bh * 0.30))
    c.rrect((0, y0, W, H), rb, fill=base_c + (255,))
    c.rrect((0, y0, W, y0 + rb), rs, fill=base_c + (255,))
    c.rrect((0, y0, W, y0 + deck), rs, fill=deck_c + (255,))
    body = c.done()
    # Front face: darken toward the bottom so the base reads as a solid slab.
    arr = np.asarray(body).astype(np.float32)
    ys = np.arange(H, dtype=np.float32)
    f = np.where(ys >= y0 + deck, 1 - 0.32 * (ys - y0 - deck) / max(1, H - y0 - deck), 1.0)
    arr[..., :3] *= f[:, None, None]
    body = Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA")
    # Lip notch: a shallow scoop in the middle of the front edge.
    nw, nd = round(0.15 * sw), max(2, round(bh * 0.40))
    notch = Canvas(nw, nd)
    notch.rrect((0, -nd, nw, nd), nd, fill=mix(base_c, (0, 0, 0), 0.28) + (255,))
    body.alpha_composite(notch.done(), ((W - nw) // 2, y0))

    sx, sy = n["sx"], n["sy"]
    rt, rbm = 0.011 * sw, 0.004 * sw
    overlays = []
    want_notch = opts.get("notch", "auto")
    if want_notch == "auto":
        want_notch = sw / sh < 1.585   # notched MacBooks record ~1.54:1, others 16:10
    if want_notch:
        nw2, nh2 = round(0.13 * sw), round(0.0245 * sw)
        o = Canvas(nw2, nh2 + 2)
        o.rrect((0, -nh2, nw2, nh2 + 2), nh2 * 0.45, fill=(8, 8, 10, 255))
        overlays.append((o.done(), (sx + (sw - nw2) // 2, sy - 2)))
    shadow, off = make_shadow(body.getchannel("A"), [(0.03 * H, 0.45, 0.022 * H), (0.006 * H, 0.32, 0.004 * H)])
    return Geo(body, (sx, sy), (sw, sh), corner_mask(sw, sh, (rt, rt, rbm, rbm)), overlays, shadow, off)


def window_numbers(sw: int, sh: int, opts: dict) -> dict:
    tb = max(16, round(0.034 * sw)) if opts.get("titlebar") else 0
    return dict(tb=tb, r=max(4, round(0.016 * min(sw, sh + tb))), W=sw, H=sh + tb, sx=0, sy=tb)


def build_window(sw: int, sh: int, opts: dict) -> Geo:
    n = window_numbers(sw, sh, opts)
    tb, r, W, H = n["tb"], n["r"], n["W"], n["H"]
    light = opts.get("titlebar") != "dark"
    tbc = (236, 236, 236) if light else (42, 42, 44)
    c = Canvas(W, H, fill=(0, 0, 0, 0))
    c.rrect((0, 0, W, H), r, fill=(tbc if tb else (0, 0, 0)) + (255,))
    if tb:
        dd, gap, cy = tb * 0.44, tb * 0.34, tb / 2
        for i, col in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
            cx = tb * 0.5 + i * (dd + gap) + dd / 2
            c.ellipse((cx - dd / 2, cy - dd / 2, cx + dd / 2, cy + dd / 2), fill=col + (255,))
    body = c.done()
    title = opts.get("window_title")
    if tb and title:
        f = font(round(tb * 0.40), "Semibold")
        d = ImageDraw.Draw(body)
        d.text((W / 2, tb / 2), str(title), font=f, anchor="mm", fill=(80, 80, 84) if light else (200, 200, 204))
    lw = max(1.0, 0.0009 * sw)
    o = Canvas(W, H)
    o.rrect((0, 0, W, H), r, outline=(0, 0, 0, 90), width=lw)
    o.rrect((lw, lw, W - lw, H - lw), r - lw, outline=(255, 255, 255, 34), width=lw)
    overlays = ring_strips(o.done(), round(r + 3 * lw + 2))
    mask = corner_mask(sw, sh, (0, 0, r, r) if tb else (r, r, r, r))
    m = max(W, H)
    shadow, off = make_shadow(body.getchannel("A"), [(0.032 * m, 0.50, 0.018 * H), (0.004 * m, 0.35, 0.002 * H)])
    return Geo(body, (0, tb), (sw, sh), mask, overlays, shadow, off)


def device_numbers(kind: str, sw: int, sh: int, opts: dict) -> tuple[int, int, int, int]:
    """(body W, body H, screen x, screen y) without drawing, for layout."""
    if kind in PHONES:
        n = phone_numbers(sw, sh, kind)
    elif kind == "macbook":
        n = mac_numbers(sw, sh)
    else:
        n = window_numbers(sw, sh, opts)
    return n["W"], n["H"], n["sx"], n["sy"]


# ---------------------------------------------------------------- background

def accent_hue(images: list[Image.Image]) -> float | None:
    """The dominant saturated hue of the content (its accent color), or None for gray UIs."""
    px = []
    for im in images:
        small = im.copy()
        small.thumbnail((96, 96), Image.BOX)
        px.append(np.asarray(small, np.float32).reshape(-1, 3) / 255.0)
    a = np.concatenate(px)
    mx, mn = a.max(1), a.min(1)
    chroma = mx - mn
    sel = (chroma > 0.16) & (mx > 0.22)
    if sel.mean() < 0.006:
        return None
    r, g, b = a[sel].T
    c = chroma[sel]
    m = mx[sel]
    h = np.where(m == r, ((g - b) / c) % 6, np.where(m == g, (b - r) / c + 2, (r - g) / c + 4)) / 6.0
    hist, _ = np.histogram(h, bins=36, range=(0, 1), weights=c)
    hist = hist + 0.5 * (np.roll(hist, 1) + np.roll(hist, -1))
    peak = (np.argmax(hist) + 0.5) / 36
    near = np.abs(((h - peak + 0.5) % 1) - 0.5) < 0.06
    ang = h[near] * 2 * math.pi
    return float((math.atan2(np.sin(ang).mean(), np.cos(ang).mean()) / (2 * math.pi)) % 1)


def palette(mode: str, hue: float | None) -> dict:
    s = 1.0
    if hue is None:
        hue, s = 0.61, 0.22   # quiet blue-gray when the UI has no accent color
    if mode == "auto-light":
        return dict(tl=hsl(hue, 0.42 * s, 0.86), br=hsl(hue + 0.07, 0.38 * s, 0.74),
                    glows=[(0.18, 0.12, 0.55, hsl(hue - 0.04, 0.55 * s, 0.93), 0.7),
                           (0.9, 0.88, 0.5, hsl(hue + 0.13, 0.45 * s, 0.80), 0.55)])
    if mode == "auto-dark":
        return dict(tl=hsl(hue, 0.42 * s, 0.19), br=hsl(hue + 0.07, 0.35 * s, 0.07),
                    glows=[(0.2, 0.14, 0.55, hsl(hue - 0.03, 0.6 * s, 0.36), 0.6),
                           (0.88, 0.86, 0.5, hsl(hue + 0.12, 0.5 * s, 0.22), 0.5)])
    return dict(tl=hsl(hue, 0.55 * s, 0.46), br=hsl(hue + 0.07, 0.5 * s, 0.21),
                glows=[(0.18, 0.12, 0.55, hsl(hue - 0.035, 0.68 * s, 0.62), 0.6),
                       (0.9, 0.9, 0.5, hsl(hue + 0.13, 0.55 * s, 0.38), 0.5)])


def mesh(W: int, H: int, tl, br, glows) -> Image.Image:
    w, h = max(32, W // 8), max(32, H // 8)
    v, u = np.mgrid[0:h, 0:w].astype(np.float32)
    u /= w - 1
    v /= h - 1
    t = np.clip(u * 0.42 + v * 0.58, 0, 1)[..., None]
    img = np.array(tl, np.float32) * (1 - t) + np.array(br, np.float32) * t
    ax, ay = W / max(W, H), H / max(W, H)
    for gx, gy, rad, col, alpha in glows:
        d2 = ((u - gx) * ax) ** 2 + ((v - gy) * ay) ** 2
        g = (np.exp(-d2 / (rad * rad) * 2.2) * alpha)[..., None]
        img = img * (1 - g) + np.array(col, np.float32) * g
    up = Image.fromarray(img.clip(0, 255).astype(np.uint8), "RGB").resize((W, H), Image.BICUBIC)
    return dither(up)


def dither(img: Image.Image) -> Image.Image:
    """Fine static grain so smooth gradients don't band after H.264."""
    rng = np.random.default_rng(7)
    arr = np.asarray(img, np.int16)
    noise = rng.normal(0, 1.3, arr.shape[:2]).round().astype(np.int16)[..., None]
    return Image.fromarray((arr + noise).clip(0, 255).astype(np.uint8), "RGB")


def blur_bg(frame: Image.Image, W: int, H: int) -> Image.Image:
    sw, sh = max(24, W // 20), max(24, H // 20)
    small = ImageOps.fit(frame, (sw, sh), Image.BOX)
    small = small.filter(ImageFilter.GaussianBlur(max(1.5, sw / 14)))
    a = np.asarray(small, np.float32)
    luma = (a @ np.array([0.299, 0.587, 0.114], np.float32))[..., None]
    a = luma + (a - luma) * 1.6          # more color: light UIs blur to plain gray otherwise
    a = a * (0.52 - 0.12 * (luma / 255))  # darker, light content darkened more
    return Image.fromarray(a.clip(0, 255).astype(np.uint8), "RGB").resize((W, H), Image.BICUBIC)


# -------------------------------------------------------------------- scene

@dataclass
class Key:
    t: float
    rect: tuple[float, float, float, float]   # x, y, w, h in master px
    ease: str


class Device:
    def __init__(self, i: int, d: dict, base: Path):
        if not isinstance(d, dict) or not d.get("src"):
            raise SpecError(f"devices[{i}]: needs \"src\"")
        self.i = i
        self.opts = d
        self.src = Source((base / d["src"]).expanduser(), d.get("trim"), d.get("speed", 1))
        w, h = self.src.size
        a = w / h
        kind = d.get("type") or "auto"
        if kind == "auto":
            kind = "iphone" if a < 0.62 else ("macbook" if 1.5 <= a <= 1.66 and w >= 2400 else "window")
        if kind not in TYPES:
            raise SpecError(f"devices[{i}]: type {kind!r}; use {', '.join(sorted(TYPES))} or auto")
        self.type = kind
        if kind in PHONES and not 0.38 < a < 0.62:
            warn(f"devices[{i}] {self.src.path.name}: {w}x{h} doesn't look like a portrait phone screen")
        if kind == "macbook" and not 1.3 < a < 1.8:
            warn(f"devices[{i}] {self.src.path.name}: {w}x{h} doesn't look like a full Mac screen; try type window")
        self.color = self._color(d.get("color"))
        self.intro = d.get("intro", "rise")
        if self.intro not in ("rise", "fade", "none"):
            raise SpecError(f"devices[{i}]: intro is rise, fade or none")
        self.delay = float(d.get("delay", 0))
        self.box = d.get("box")
        nom = 1000
        bw, bh, sx, sy = device_numbers(kind, nom, round(nom / a), d)
        self.body_aspect = bw / bh
        self.screen_frac = nom / bh   # screen width / body height
        self.tilt = self._tilt_keys(d.get("tilt"))
        sway = d.get("sway")
        if sway is True:
            sway = {}
        if sway is not None and sway is not False and not isinstance(sway, dict):
            raise SpecError(f"devices[{i}].sway: true or {{yaw, pitch, roll, bob, period}}")
        self.sway = None if sway in (None, False) else dict(
            yaw=float(sway.get("yaw", 3)), pitch=float(sway.get("pitch", 1.5)), roll=float(sway.get("roll", 0)),
            bob=float(sway.get("bob", 0.006)), period=float(sway.get("period", 8)))
        self.tilted = bool(self.tilt or self.sway)
        if self.tilted and kind == "macbook":
            raise SpecError(f"devices[{i}]: tilt/sway works for phones and windows, not macbook")
        self.depth = float(d.get("depth", 0.058 if kind in PHONES else 0.0))   # thickness / body height
        self.persp = float(d.get("perspective", 3.0))     # camera distance in body heights
        self.glare = float(d.get("glare", 0.05))
        self.frame_size = None

    def _tilt_keys(self, v) -> list[dict]:
        if not v:
            return []
        if isinstance(v, dict):
            v = [dict(v, t=0)]
        if not isinstance(v, list):
            raise SpecError(f"devices[{self.i}].tilt: {{yaw, pitch, roll}} or a list of keys with t")
        out = []
        for j, k in enumerate(v):
            if not isinstance(k, dict) or "t" not in k:
                raise SpecError(f"devices[{self.i}].tilt[{j}]: needs t (seconds)")
            key = {"t": float(k["t"]), "ease": k.get("ease", "smooth")}
            if key["ease"] not in EASES:
                raise SpecError(f"devices[{self.i}].tilt[{j}]: ease is {', '.join(EASES)}")
            for ax in ("yaw", "pitch", "roll"):
                key[ax] = float(k.get(ax, 0))
                if abs(key[ax]) > 60:
                    raise SpecError(f"devices[{self.i}].tilt[{j}]: {ax} {key[ax]:g} is outside ±60°")
            out.append(key)
        for a, b in zip(out, out[1:]):
            if b["t"] < a["t"]:
                raise SpecError(f"devices[{self.i}].tilt: keys must be in time order")
        return out

    def pose(self, t: float, Mh: int) -> tuple[float, float, float, float]:
        """(yaw, pitch, roll, vertical bob in master px) at output second t."""
        ks = self.tilt
        vals = [0.0, 0.0, 0.0]
        if ks:
            vals = [ks[-1][ax] for ax in ("yaw", "pitch", "roll")]
            if t <= ks[0]["t"]:
                vals = [ks[0][ax] for ax in ("yaw", "pitch", "roll")]
            else:
                for a, b in zip(ks, ks[1:]):
                    if t <= b["t"]:
                        p = 1.0 if b["t"] <= a["t"] else (t - a["t"]) / (b["t"] - a["t"])
                        e = EASES[b["ease"]](p)
                        vals = [a[ax] + (b[ax] - a[ax]) * e for ax in ("yaw", "pitch", "roll")]
                        break
        bob = 0.0
        if self.sway:
            s = self.sway
            ph = 2 * math.pi * t / s["period"]
            vals[0] += s["yaw"] * math.sin(ph)
            vals[1] += s["pitch"] * math.sin(ph + 1.3)
            vals[2] += s["roll"] * math.sin(ph + 2.4)
            bob = s["bob"] * Mh * math.sin(ph + 2.1)
        return vals[0], vals[1], vals[2], bob

    def _color(self, name):
        if self.type == "window":
            return None
        table = MAC_COLORS if self.type == "macbook" else PHONE_COLORS
        name = name or ("space-black" if self.type == "macbook" else "black")
        if name in table:
            return table[name]
        if isinstance(name, str) and name.startswith("#"):
            c = hex_rgb(name)
            if self.type == "macbook":
                return (c, mix(c, (255, 255, 255), 0.12), mix(c, (255, 255, 255), 0.3))
            return (c, mix(c, (255, 255, 255), 0.4))
        raise SpecError(f"devices[{self.i}]: color {name!r}; use {', '.join(table)} or #hex")

    def build(self, sw: int, cx: float, cy: float) -> None:
        w, h = self.src.size
        sh = max(2, round(sw * h / w))
        if self.type in PHONES:
            self.geo = build_phone(sw, sh, self.type, self.color, self.opts)
        elif self.type == "macbook":
            self.geo = build_macbook(sw, sh, self.color, self.opts)
        else:
            self.geo = build_window(sw, sh, self.opts)
        bw, bh = self.geo.body.size
        self.pos = (round(cx - bw / 2), round(cy - bh / 2))
        self.screen_abs = (self.pos[0] + self.geo.screen[0], self.pos[1] + self.geo.screen[1])
        self.first_m = self.src.first.resize(self.geo.size, Image.LANCZOS)
        self.frame_size = self.geo.size
        ox, oy = self.geo.shadow_off
        sw_, sh_ = self.geo.shadow.size
        self.bbox = (self.pos[0] + ox, self.pos[1] + oy, self.pos[0] + ox + sw_, self.pos[1] + oy + sh_)

    def intro_state(self, t: float, M_h: int) -> tuple[int, float] | None:
        if self.intro == "none" or t >= self.delay + 0.8:
            return None
        p = (t - self.delay) / 0.8
        if p <= 0:
            return (round(0.10 * M_h) if self.intro == "rise" else 0, 0.0)
        e = ease_out(p)
        dy = round((1 - e) * 0.10 * M_h) if self.intro == "rise" else 0
        return dy, clamp(p / 0.55, 0, 1)

    # ---- 3D tilt: the flat device (body + screen + overlays) is drawn at q x the
    # master scale, then projected through a pinhole camera onto the canvas and
    # reduced by q, so the screen is resampled once with antialiasing.
    PAD = 4

    def prepare_tilt(self, draft: bool) -> None:
        sw = self.geo.size[0]
        self.q = 1 if draft or self.src.size[0] / sw < 1.4 else 2
        if self.q == 1:
            self.hgeo = self.geo
        else:
            w, h = self.src.size
            hw = sw * self.q
            hh = max(2, round(hw * h / w))
            self.hgeo = (build_phone(hw, hh, self.type, self.color, self.opts) if self.type in PHONES
                         else build_window(hw, hh, self.opts))
        self.frame_size = self.hgeo.size
        self.first_m = self.src.first.resize(self.frame_size, Image.LANCZOS)
        base = self.color[0] if self.type in PHONES else (40, 40, 44)
        hl = self.color[1] if self.type in PHONES else (90, 90, 96)
        self.base_rgb = base
        # Back to front: the far half of the band in shade, the near half catching light.
        self.side_cols = [mix(base, (0, 0, 0), 0.45), mix(base, hl, 0.30)]
        P = self.PAD * self.q
        b = self.hgeo.body
        self.h_alpha = Image.new("L", (b.size[0] + 2 * P, b.size[1] + 2 * P), 0)
        self.h_alpha.paste(b.getchannel("A"), (P, P))
        gw, gh = max(8, self.hgeo.size[0] // 10), max(8, self.hgeo.size[1] // 10)
        v, u = np.mgrid[0:gh, 0:gw].astype(np.float32)
        self._glare_s = (u / (gw - 1)) * 0.62 + (v / (gh - 1)) * 0.38
        self._flat = None

    def _flat_image(self, img: Image.Image, yaw: float, pitch: float) -> Image.Image:
        g = self.hgeo
        cached = self._flat
        if cached is not None and cached[0] is img:
            comp = cached[1]
        else:
            P = self.PAD * self.q
            comp = Image.new("RGBA", (g.body.size[0] + 2 * P, g.body.size[1] + 2 * P), self.base_rgb + (0,))
            comp.paste(g.body, (P, P))
            comp.paste(img, (P + g.screen[0], P + g.screen[1]), g.mask)
            for ov, (ox, oy) in g.overlays:
                paste_rgba(comp, ov, (P + ox, P + oy))
            self._flat = (img, comp)
        if self.glare <= 0:
            return comp
        # A soft diagonal reflection on the glass that slides as the device turns.
        c = 0.5 - yaw / 45 + pitch / 90
        band = self.glare * np.exp(-(((self._glare_s - c) / 0.17) ** 2))
        if band.max() < 0.004:
            return comp
        G = Image.fromarray((band * 255 + 0.5).astype(np.uint8), "L").resize(g.size, Image.BILINEAR)
        G = Image.fromarray((np.asarray(G, np.uint16) * np.asarray(g.mask, np.uint16) // 255).astype(np.uint8), "L")
        out = comp.copy()
        P = self.PAD * self.q
        x, y = P + g.screen[0], P + g.screen[1]
        out.paste((255, 255, 255, 255), (x, y, x + g.size[0], y + g.size[1]), G)
        return out

    def _project(self, pts: np.ndarray, R: np.ndarray, C: np.ndarray, bh: float) -> np.ndarray:
        P = pts @ R.T
        f = self.persp * bh
        s = f / (f - P[:, 2])
        return C + P[:, :2] * s[:, None]

    def project_point(self, x: float, y: float, t: float, Mh: int) -> tuple[float, float]:
        """A master-canvas point on the flat device to where the tilted device shows it."""
        yaw, pitch, roll, bob = self.pose(t, Mh)
        bw, bh = self.geo.body.size
        cx, cy = self.pos[0] + bw / 2, self.pos[1] + bh / 2
        p = self._project(np.array([[x - cx, y - cy, 0.0]]), rotation(yaw, pitch, roll),
                          np.array([cx, cy + bob]), bh)
        return float(p[0, 0]), float(p[0, 1])

    def draw_tilted(self, canvas: Image.Image, t: float, img: Image.Image, dy: float, alpha: float,
                    Mh: int) -> None:
        yaw, pitch, roll, bob = self.pose(t, Mh)
        R = rotation(yaw, pitch, roll)
        q, P = self.q, self.PAD
        bw, bh = self.geo.body.size
        C = np.array([self.pos[0] + bw / 2, self.pos[1] + bh / 2 + dy + bob])
        hw, hh = bw / 2 + P, bh / 2 + P
        corners = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], np.float64)
        d = self.depth * bh
        zs = [-d, -d / 2] if d > 0 else []
        quads = {z: self._project(np.c_[corners, np.full(4, z)], R, C, bh) for z in zs + [0.0]}

        # Shadow: the flat drop shadow, laid in the device's back plane.
        sh = self.geo.shadow
        so = self.geo.shadow_off
        sw_, sh_ = sh.size
        sc = np.array([[so[0], so[1]], [so[0] + sw_, so[1]], [so[0] + sw_, so[1] + sh_], [so[0], so[1] + sh_]],
                      np.float64) - [bw / 2, bh / 2]
        sq = self._project(np.c_[sc, np.full(4, -d)], R, C, bh)
        sx0, sy0 = np.floor(sq.min(0)).astype(int)
        sx1, sy1 = np.ceil(sq.max(0)).astype(int)
        coeffs = homography([(0, 0), (sw_, 0), (sw_, sh_), (0, sh_)], sq - [sx0, sy0])
        sa = sh.getchannel("A").transform((int(sx1 - sx0), int(sy1 - sy0)), Image.PERSPECTIVE, coeffs,
                                          Image.BILINEAR)
        if alpha < 1:
            sa = sa.point(lambda v: round(v * alpha))
        canvas.paste((0, 0, 0), (int(sx0), int(sy0), int(sx1), int(sy1)), sa)

        allp = np.vstack(list(quads.values()))
        x0, y0 = (np.floor(allp.min(0)) - 2).astype(int)
        x1, y1 = (np.ceil(allp.max(0)) + 2).astype(int)
        RW, RH = int(x1 - x0) * q, int(y1 - y0) * q
        fw, fh = self.h_alpha.size
        src = [(0, 0), (fw, 0), (fw, fh), (0, fh)]
        layer = Image.new("RGBA", (RW, RH), self.side_cols[0] + (0,))
        for z, col in zip(zs, self.side_cols):
            a = self.h_alpha.transform((RW, RH), Image.PERSPECTIVE,
                                       homography(src, (quads[z] - [x0, y0]) * q), Image.BILINEAR)
            layer.paste(col + (255,), (0, 0, RW, RH), a)
        flat = self._flat_image(img, yaw, pitch)
        front = flat.transform((RW, RH), Image.PERSPECTIVE, homography(src, (quads[0.0] - [x0, y0]) * q),
                               Image.BICUBIC)
        layer = Image.alpha_composite(layer, front)
        if q > 1:
            layer = layer.reduce(q)
        m = layer.getchannel("A")
        if alpha < 1:
            m = m.point(lambda v: round(v * alpha))
        canvas.paste(layer.convert("RGB"), (int(x0), int(y0)), m)


def paste_rgba(canvas: Image.Image, img: Image.Image, pos, alpha: float = 1.0) -> None:
    if alpha <= 0:
        return
    if alpha >= 1:
        canvas.paste(img, pos, img)
    else:
        canvas.paste(img, pos, img.getchannel("A").point(lambda v: round(v * alpha)))


def safe_box(W: int, H: int, title_bottom: float, pad) -> tuple[float, float, float, float]:
    a = W / H
    if pad is not None:
        p = float(pad) * min(W, H)
        l = r = t = b = p
    elif a < 0.7:      # 9:16 — keep clear of the Reels UI at the bottom
        l = r = 0.07 * W
        t, b = 0.11 * H, 0.16 * H
    elif a < 0.9:      # 4:5
        l = r = 0.08 * W
        t = b = 0.07 * H
    elif a < 1.2:
        l = r = t = b = 0.08 * min(W, H)
    else:
        l = r = 0.06 * W
        t = b = 0.09 * H
    if title_bottom:
        t = max(t, title_bottom + 0.025 * H)
    return l, t, W - r, H - b


def text_width(s: str, f, tracking: float = 0.0) -> float:
    """Width of s without its *accent* markers, with tracking (a fraction of the size)."""
    plain = s.replace("*", "")
    return f.getlength(plain) + tracking * f.size * max(0, len(plain) - 1)


def wrap(text: str, f, max_w: float, draw, tracking: float = 0.0) -> list[str]:
    lines: list[str] = []
    for para in str(text).split("\n"):
        cur = ""
        for word in para.split():
            trial = f"{cur} {word}".strip()
            if not cur or text_width(trial, f, tracking) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


class Scene:
    def __init__(self, spec: dict, base: Path, draft: bool = False, still: bool = False, poster: bool = False):
        self.spec = spec
        self.base_dir = base
        self.draft = draft
        self.still = still
        self.poster = poster    # a PNG post: the title stays for good
        W0, H0 = parse_format(spec.get("format", "reel"))
        scale = float(spec.get("scale", 1)) * (0.5 if draft else 1)
        self.W, self.H = even(W0 * scale), even(H0 * scale)
        self.fps = float(spec.get("fps", 60))
        if draft:
            self.fps = min(self.fps, 30)
        devs = spec.get("devices")
        if not isinstance(devs, list) or not 1 <= len(devs) <= 3:
            raise SpecError("devices: a list of 1–3 devices")
        self.devices = [Device(i, d, base) for i, d in enumerate(devs)]
        if len(self.devices) > 1 and not any("delay" in d for d in devs):
            for i, d in enumerate(self.devices):
                d.delay = 0.12 * i
        if still:
            for d in self.devices:
                d.intro = "none"

        # Titles (output px; drawn after the camera, so they never zoom). "title" is
        # one title, "titles" a list of captions, each shown from..until.
        raw = spec.get("titles") or []
        if not isinstance(raw, list):
            raise SpecError("titles: a list of {text, from, until}")
        if spec.get("title"):
            raw = [spec["title"]] + raw
        self.titles = [self._title(t) for t in raw]
        title_bottom = max((T["bottom"] for T in self.titles if T.get("reserve", True)), default=0)

        # Layout at zoom 1, output px.
        safe = safe_box(self.W, self.H, title_bottom, spec.get("padding"))
        places, self.order = self._layout(safe, spec.get("layout", "auto"))

        # Internal (master) canvas: big enough that zooms stay sharp, never
        # bigger than the source detail allows.
        zmax = self._max_zoom()
        need = max(d.src.size[0] / (bh * d.screen_frac) for d, (_, _, bh) in zip(self.devices, places))
        k = clamp(min(zmax, need), 1.0, 3.0)
        k = min(k, math.sqrt(MAX_MASTER_PX / (self.W * self.H)))
        if draft:
            k = min(k, 1.5)
        self.k = max(1.0, k)
        self.Mw, self.Mh = round(self.W * self.k), round(self.H * self.k)
        for d, (cx, cy, bh) in zip(self.devices, places):
            d.build(max(8, round(bh * d.screen_frac * self.k)), cx * self.k, cy * self.k)
            if d.pos[0] < 0 or d.pos[1] < 0 or d.pos[0] + d.geo.body.size[0] > self.Mw \
                    or d.pos[1] + d.geo.body.size[1] > self.Mh:
                warn(f"devices[{d.i}] sticks out of the canvas; check its box")
            if d.tilted:
                d.prepare_tilt(draft)

        self.bg, self.bg_dynamic, self.bg_dev = self._background(spec.get("background", "auto"))
        self.duration = self._duration()
        self.keys = self._camera()
        for T in self.titles:
            self._render_title(T)
        self.taps = self._taps(spec.get("taps") or [])
        overlap = any(self._intersects(a.bbox, b.bbox)
                      for i, a in enumerate(self.devices) for b in self.devices[i + 1:])
        self.bake = not self.bg_dynamic and not overlap and not any(d.tilted for d in self.devices)
        if self.bake:
            self.base = self.bg.copy()
            for i in self.order:
                d = self.devices[i]
                paste_rgba(self.base, d.geo.shadow, (d.pos[0] + d.geo.shadow_off[0], d.pos[1] + d.geo.shadow_off[1]))
                paste_rgba(self.base, d.geo.body, d.pos)
        self.resample = Image.BILINEAR if draft else Image.LANCZOS

    # ---- setup helpers
    @staticmethod
    def _intersects(a, b) -> bool:
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    def _title(self, t):
        if not t:
            return None
        if isinstance(t, str):
            t = {"text": t}
        if not t.get("text"):
            raise SpecError("title: needs \"text\"")
        W, H = self.W, self.H
        portrait = W / H < 1.0
        sz = t.get("size")
        if sz is None:
            size = round((0.062 if portrait else 0.042) * W)
        else:   # a fraction of the width, or px at 1080 wide
            size = round(sz * W) if sz < 1 else round(sz * W / 1080)
        max_w = float(t.get("width", 0.86)) * W
        align = t.get("align", "center")
        if align not in ("center", "left"):
            raise SpecError('title: align is "center" or "left"')
        probe_img = ImageDraw.Draw(Image.new("L", (8, 8)))
        min_size = round(0.038 * W)
        tracking = float(t.get("tracking", 0))
        while True:
            f = font(size, t.get("weight", "Bold"), t.get("font", self.spec.get("font")))
            lines = wrap(t["text"], f, max_w, probe_img, tracking)
            if (len(lines) <= 3 and all(text_width(x, f, tracking) <= max_w for x in lines)) or size <= min_size:
                break
            size = max(min_size, round(size * 0.92))
        lh = round(size * 1.16)
        top = float(t["top"]) * H if t.get("top") is not None else (0.085 if W / H < 0.7 else 0.06) * H
        return dict(text=t["text"], font=f, size=size, lines=lines, lh=lh, top=top,
                    bottom=top + lh * len(lines), until=t.get("until", 2.5), start=float(t.get("from", 0)),
                    reserve=t.get("reserve", True), color=t.get("color"), plate=bool(t.get("plate", False)),
                    tracking=tracking, accent=t.get("accent", "#ffba8c"),
                    x=float(t.get("x", 0.5)), align=align)

    def _render_title(self, T: dict) -> None:
        f, lines, lh, size = T["font"], T["lines"], T["lh"], T["size"]
        pad = round(size * 0.6)
        w, h = self.W, lh * len(lines) + 2 * pad
        y0 = round(T["top"]) - pad
        # x is the line centre (align center) or the left edge (align left), 0..1 of the width
        ax, left = T["x"] * w, T["align"] == "left"
        mw = max(text_width(x, f, T["tracking"]) for x in lines)
        rx0, rx1 = (0, w) if (ax == w / 2 and not left) else \
            (max(0, round(ax if left else ax - mw / 2)), min(w, round(ax + mw if left else ax + mw / 2)))
        region = self.bg.resize((self.W, self.H), Image.BOX).crop((rx0, max(0, y0), rx1, min(self.H, y0 + h)))
        lum = luminance(np.asarray(region, np.float32).reshape(-1, 3).mean(0))
        if T["color"]:
            col = hex_rgb(T["color"])
        elif T["plate"]:
            col = (255, 255, 255)
        else:
            col = (255, 255, 255) if lum < 0.42 else (22, 22, 26)
        txt = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(txt)
        paint = Image.new("RGB", (w, h), col)     # per-glyph colour: *words* get the accent
        dp = ImageDraw.Draw(paint)
        acc = hex_rgb(T["accent"]) if T["accent"] else col
        ascent, descent = f.getmetrics()
        tr = T["tracking"] * size
        on = False
        for i, line in enumerate(lines):
            base = pad + i * lh + lh / 2 + (ascent - descent) / 2
            x0 = ax if left else ax - text_width(line, f, T["tracking"]) / 2
            plain = ""
            for ch in line:
                if ch == "*":
                    on = not on
                    continue
                x = x0 + f.getlength(plain) + tr * len(plain)   # keeps kerning, adds tracking
                plain += ch
                if ch.isspace():
                    continue
                d.text((x, base), ch, font=f, anchor="ls", fill=255)
                if on:
                    dp.text((x, base), ch, font=f, anchor="ls", fill=acc, stroke_width=3, stroke_fill=acc)
        col_img = paint
        layer = Image.new("RGBA", (w, h), col + (0,))
        if T["plate"]:    # a dark rounded plate keeps the text readable over a zoomed screen
            px, py = size * 0.55, pad * 0.45
            pl = Canvas(w, h)
            l0, r0 = (ax, ax + mw) if left else (ax - mw / 2, ax + mw / 2)
            pl.rrect((l0 - px, py, r0 + px, h - py), size * 0.45, fill=(18, 16, 30, 170))
            layer = pl.done()
            layer.alpha_composite(Image.merge("RGBA", (*col_img.split(), txt)))
        elif luminance(col) > 0.5:
            sh = txt.filter(ImageFilter.GaussianBlur(size * 0.14)).point(lambda v: round(v * 0.5))
            shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            shadow.putalpha(sh)
            layer = Image.alpha_composite(shadow, Image.merge("RGBA", (*col_img.split(), txt)))
        else:
            layer = Image.merge("RGBA", (*col_img.split(), txt))
        T["img"], T["pos"] = layer, (0, y0)

    def _taps(self, taps) -> list[dict]:
        """Touch markers: {"t": s, "device": 0, "focus": [x, y]} in output seconds and
        0..1 of the device screen. Drawn on the canvas, so they zoom with the camera."""
        out = []
        for j, k in enumerate(taps):
            if "t" not in k or "focus" not in k:
                raise SpecError(f"taps[{j}]: needs t and focus")
            x, y = self._point(k, f"taps[{j}]")
            d = self.devices[int(k.get("device", 0))]
            rel = float(k.get("release", 0.4))
            if not 0.05 <= rel <= 1.0:
                raise SpecError(f"taps[{j}]: release is 0.05..1 s")
            hold = float(k.get("hold", 0))
            if not 0 <= hold <= 10:
                raise SpecError(f"taps[{j}]: hold is 0..10 s")
            x2, y2 = x, y
            if "to" in k:   # a drag: the pressed finger moves to `to` over `hold`
                if hold <= 0:
                    raise SpecError(f"taps[{j}]: a drag (to) needs hold > 0, its duration")
                x2, y2 = self._point({"focus": k["to"], "device": k.get("device", 0)}, f"taps[{j}].to")
            out.append(dict(t=float(k["t"]), x=x, y=y, x2=x2, y2=y2, r=0.075 * d.geo.size[0],
                            dev=d, rel=rel, hold=hold))
        return out

    def _draw_taps(self, canvas: Image.Image, t: float) -> None:
        for T in self.taps:
            dt = t - T["t"]
            hold = T["hold"]
            if not -0.3 <= dt <= 0.15 + hold + T["rel"]:
                continue
            m = 0.0                 # how far a drag has moved, 0..1
            if dt < 0:              # finger arrives
                p = ease_out((dt + 0.3) / 0.3)
                scale, a, ring = 0.7 + 0.3 * p, p, 0.0
            elif dt < 0.15:         # press
                scale, a, ring = 1 - 0.12 * ease_in_out(dt / 0.15), 1.0, 0.0
            elif dt < 0.15 + hold:  # held down (and moving, for a drag)
                scale, a, ring = 0.88, 1.0, 0.0
                m = ease_in_out((dt - 0.15) / hold)
            else:                   # release: a ripple spreads and fades
                p = (dt - 0.15 - hold) / T["rel"]
                scale, a, ring = 0.88 * (1 - 0.3 * p), 1 - ease_in_out(p), ease_out(p)
                m = 1.0
            r = T["r"]
            tx, ty = T["x"] + (T["x2"] - T["x"]) * m, T["y"] + (T["y2"] - T["y"]) * m
            if T["dev"].tilted:
                tx, ty = T["dev"].project_point(tx, ty, t, self.Mh)
            box = round(r * 2.4)
            L, c = Canvas(box * 2, box * 2), box

            def ring_at(rad: float, col, width: float) -> None:
                L.d.ellipse([round(v * SS) for v in (c - rad, c - rad, c + rad, c + rad)],
                            outline=col, width=max(1, round(width * SS)))

            rr = r * scale
            L.ellipse((c - rr, c - rr, c + rr, c + rr), (28, 28, 36, round(95 * a)))
            ring_at(rr, (255, 255, 255, round(235 * a)), max(2.0, r * 0.07))
            if ring:
                ring_at(r * (1 + 0.9 * ring), (255, 255, 255, round(200 * (1 - ring) * a)), max(2.0, r * 0.06))
            img = L.done()
            paste_rgba(canvas, img, (round(tx - c), round(ty - c)))

    def _layout(self, safe, mode: str):
        devs = self.devices
        n = len(devs)
        if any(d.box for d in devs):
            if not all(d.box for d in devs):
                raise SpecError("box: give every device a box, or none")
            out = []
            for d in devs:
                if not (isinstance(d.box, list) and len(d.box) == 3):
                    raise SpecError(f"devices[{d.i}].box is [center_x, center_y, body_height], 0..1 of the canvas")
                out.append((d.box[0] * self.W, d.box[1] * self.H, d.box[2] * self.H))
            return out, list(range(n))
        portrait = self.W / self.H < 0.9
        has_phone = any(d.type in PHONES for d in devs)
        has_big = any(d.type not in PHONES for d in devs)
        if mode == "auto":
            if n == 1:
                mode = "row"
            elif has_phone and has_big:
                mode = "overlap"
            elif has_phone:
                mode = "overlap" if n == 3 and portrait else "row"
            else:
                mode = "column" if portrait else "row"
        rel: list[tuple[float, float, float]] = []   # (cx, cy, body h) in relative units
        order = list(range(n))
        if mode in ("row", "column") or n == 1:
            hs = [PHYS_H[d.type] for d in devs]
            if mode == "column":
                gap = 0.12 * min(hs)
                y = 0.0
                for d, hh in zip(devs, hs):
                    rel.append((0.0, y + hh / 2, hh))
                    y += hh + gap
            else:
                gap = 0.10 * min(h * d.body_aspect for h, d in zip(hs, devs))
                x = 0.0
                for d, hh in zip(devs, hs):
                    w = hh * d.body_aspect
                    rel.append((x + w / 2, 0.0, hh))
                    x += w + gap
        elif mode == "overlap":
            bigs = [d for d in devs if d.type not in PHONES]
            phones = [d for d in devs if d.type in PHONES]
            rel = [(0.0, 0.0, 1.0)] * n
            if bigs:
                if len(bigs) > 1 or len(phones) > 2:
                    raise SpecError("overlap: one Mac device plus up to two phones")
                m = bigs[0]
                mh = PHYS_H[m.type]
                mw = mh * m.body_aspect
                rel[m.i] = (0.0, 0.0, mh)
                for j, p in enumerate(phones):
                    pw = p.body_aspect
                    cx = (mw / 2 - pw * 0.25) * (1 if j == 0 else -1)
                    rel[p.i] = (cx, mh / 2 - 0.5 + 0.08, 1.0)
                order = [m.i] + [p.i for p in phones]
            else:
                w = devs[0].body_aspect
                if n == 2:
                    rel = [(0.36 * w, 0.03, 1.0), (-0.36 * w, -0.03, 0.94)]
                    order = [1, 0]
                else:
                    rel = [(0.0, 0.0, 1.0), (-0.62 * w, 0.03, 0.86), (0.62 * w, 0.03, 0.86)]
                    order = [1, 2, 0]
        else:
            raise SpecError(f"layout {mode!r}: use auto, row, column or overlap")
        x0 = min(cx - h * d.body_aspect / 2 for (cx, _, h), d in zip(rel, devs))
        x1 = max(cx + h * d.body_aspect / 2 for (cx, _, h), d in zip(rel, devs))
        y0 = min(cy - h / 2 for cx, cy, h in rel)
        y1 = max(cy + h / 2 for cx, cy, h in rel)
        sx0, sy0, sx1, sy1 = safe
        s = min((sx1 - sx0) / (x1 - x0), (sy1 - sy0) / (y1 - y0))
        ox = (sx0 + sx1) / 2 - (x0 + x1) / 2 * s
        oy = (sy0 + sy1) / 2 - (y0 + y1) / 2 * s
        return [(ox + cx * s, oy + cy * s, h * s) for cx, cy, h in rel], order

    def _max_zoom(self) -> float:
        zs = [1.0]
        for k in self.spec.get("camera") or []:
            zs.append(float(k.get("zoom", 1)))
        for z in self.spec.get("zooms") or []:
            zs.append(float(z.get("zoom", 1.8)))
        if self.spec.get("auto_zoom"):
            az = self.spec["auto_zoom"]
            zs.append(float(az.get("max", 2.0)) if isinstance(az, dict) else 2.0)
        return max(zs)

    def _background(self, v):
        Mw, Mh = self.Mw, self.Mh
        firsts = [d.src.first for d in self.devices]
        if v in ("auto", "auto-dark", "auto-light"):
            hue = self.spec.get("hue")
            if hue is not None and not 0 <= float(hue) <= 1:
                raise SpecError("hue: 0..1 (the accent hue the auto background is built from)")
            p = palette(v, accent_hue(firsts) if hue is None else float(hue))
            return mesh(Mw, Mh, p["tl"], p["br"], p["glows"]), False, 0
        if v == "blur":
            i = int(self.spec.get("background_from", 0))
            dynamic = self.devices[i].src.video and not self.still
            return blur_bg(firsts[i], Mw, Mh), dynamic, i
        if isinstance(v, str) and v.startswith("#"):
            cols = [hex_rgb(x) for x in v.split(",")]
            if len(cols) == 1:
                return dither(Image.new("RGB", (Mw, Mh), cols[0])), False, 0
            glows = [(0.85, 0.85, 0.55, cols[2], 0.6)] if len(cols) > 2 else []
            return mesh(Mw, Mh, cols[0], cols[1], glows), False, 0
        path = Path(str(v)).expanduser()
        if not path.is_absolute():
            path = self.base_dir / path
        if not path.exists():
            raise SpecError(f"background {v!r}: not auto, blur, a #color or an existing image")
        img = ImageOps.fit(ImageOps.exif_transpose(Image.open(path)).convert("RGB"), (Mw, Mh), Image.LANCZOS)
        if self.spec.get("background_blur"):
            img = img.filter(ImageFilter.GaussianBlur(float(self.spec["background_blur"]) * self.k))
        if self.spec.get("background_dim"):
            img = Image.eval(img, lambda c: round(c * (1 - float(self.spec["background_dim"]))))
        return img, False, 0

    def _duration(self) -> float:
        if self.spec.get("duration"):
            return float(self.spec["duration"])
        vids = [d.delay + d.src.length for d in self.devices if d.src.video]
        if vids:
            return max(vids)
        ends = [4.0]
        for k in self.spec.get("camera") or []:
            ends.append(float(k.get("t", 0)) + 1.5)
        for z in self.spec.get("zooms") or []:
            ends.append(float(z.get("end", 0)) + 1.5)
        return max(ends)

    def _point(self, k: dict, where: str) -> tuple[float, float]:
        if "focus" in k:
            di = int(k.get("device", 0))
            if not 0 <= di < len(self.devices):
                raise SpecError(f"{where}: device {di} doesn't exist")
            fx, fy = k["focus"]
            if not (0 <= fx <= 1 and 0 <= fy <= 1):
                raise SpecError(f"{where}: focus is [x, y] in 0..1 of the device screen")
            d = self.devices[di]
            return d.screen_abs[0] + fx * d.geo.size[0], d.screen_abs[1] + fy * d.geo.size[1]
        if "at" in k:
            ax, ay = k["at"]
            return ax * self.Mw, ay * self.Mh
        return self.Mw / 2, self.Mh / 2

    def _rect(self, k: dict, where: str) -> tuple[float, float, float, float]:
        z = float(k.get("zoom", 1))
        if not 1 <= z <= 4:
            raise SpecError(f"{where}: zoom {z} is outside 1..4")
        px, py = self._point(k, where)
        w, h = self.Mw / z, self.Mh / z
        return clamp(px - w / 2, 0, self.Mw - w), clamp(py - h / 2, 0, self.Mh - h), w, h

    def _camera(self) -> list[Key]:
        spec = self.spec
        cam, zooms = spec.get("camera"), spec.get("zooms")
        if cam and zooms:
            raise SpecError("use either camera (keyframes) or zooms (segments), not both")
        if not cam and not zooms and spec.get("auto_zoom") and any(d.src.video for d in self.devices):
            zooms = self._auto_zooms()
            print("auto zoom:", ", ".join(f"{z['start']:.1f}–{z['end']:.1f}s ×{z['zoom']:.2f} at {z['focus']}"
                                          for z in zooms) or "no candidates")
        label = "camera"
        if zooms:
            cam = self._zooms_to_keys(zooms)
            label = "zooms"
        keys: list[Key] = []
        for j, k in enumerate(cam or []):
            where = f"camera[{j}]" if label == "camera" else f"zooms (at {float(k.get('t', 0)):g}s)"
            if "t" not in k:
                raise SpecError(f"{where}: needs t (seconds)")
            ease = k.get("ease", "smooth")
            if ease not in EASES:
                raise SpecError(f"{where}: ease is {', '.join(EASES)}")
            keys.append(Key(float(k["t"]), self._rect(k, where), ease))
        for a, b in zip(keys, keys[1:]):
            if b.t < a.t:
                raise SpecError(f"camera keyframes must be in time order ({a.t} then {b.t})")
        return keys

    @staticmethod
    def _zooms_to_keys(zs: list[dict]) -> list[dict]:
        zs = sorted(zs, key=lambda z: float(z["start"]))
        keys: list[dict] = []

        def target(z):
            return {k: z[k] for k in ("zoom", "device", "focus", "at") if k in z} | {"zoom": float(z.get("zoom", 1.8))}

        for i, z in enumerate(zs):
            s, e, ramp = float(z["start"]), float(z["end"]), float(z.get("ramp", 0.6))
            if e <= s:
                raise SpecError(f"zooms[{i}]: end must be after start")
            prev = zs[i - 1] if i else None
            chained = prev is not None and s - float(prev["end"]) < ramp
            if prev is not None and s < float(prev["end"]):
                raise SpecError(f"zooms[{i}] starts before zooms[{i - 1}] ends")
            if chained:
                arrive = max(s, float(prev["end"])) + ramp
                if arrive > e:
                    raise SpecError(f"zooms[{i}]: too short to pan in ({ramp}s ramp)")
                keys.append({"t": arrive, **target(z)})
            else:
                keys.append({"t": s, "zoom": 1})
                keys.append({"t": s + ramp, **target(z)})
            keys.append({"t": e, **target(z)})
            nxt = zs[i + 1] if i + 1 < len(zs) else None
            if not (nxt is not None and float(nxt["start"]) - e < float(nxt.get("ramp", 0.6))):
                keys.append({"t": e + ramp, "zoom": 1})
        return keys

    def _auto_zooms(self) -> list[dict]:
        az = self.spec.get("auto_zoom")
        az = az if isinstance(az, dict) else {}
        zmax = float(az.get("max", 2.0))
        out = []
        for d in self.devices:
            if not d.src.video or ("device" in az and int(az["device"]) != d.i):
                continue
            segs, _, _ = activity(d.src)
            for s in segs:
                x0, y0, x1, y1 = s["box"]
                bw = max(0.05, x1 - x0) * d.geo.size[0]
                bh = max(0.03, y1 - y0) * d.geo.size[1]
                # Wide, short areas (a text field) may fill the width; tall ones need room.
                z = min(self.Mw / (bw * 1.12), self.Mh / (bh * 2.5), zmax)
                if z < 1.3:
                    continue
                start = d.delay + s["start"] / d.src.speed - 0.25
                end = d.delay + s["end"] / d.src.speed + 0.5
                if start < d.delay + 0.9:
                    start = d.delay + 0.9
                if end - start < 1.0:
                    continue
                out.append(dict(start=round(start, 2), end=round(end, 2), zoom=round(z, 2), device=d.i,
                                focus=[round((x0 + x1) / 2, 3), round((y0 + y1) / 2, 3)]))
        out.sort(key=lambda z: z["start"])
        merged: list[dict] = []
        for z in out:
            if merged and z["start"] < merged[-1]["end"] + 0.2:
                m = merged[-1]
                if m["device"] == z["device"] and math.dist(m["focus"], z["focus"]) < 0.15:
                    m["end"] = max(m["end"], z["end"])
                    continue
                m["end"] = z["start"] - 0.05
                if m["end"] - m["start"] < 1.0:
                    merged.pop()
            merged.append(z)
        return [z for z in merged if z["end"] <= self.duration + 0.5]

    # ---- per frame
    def camera_box(self, t: float) -> tuple[float, float, float, float]:
        keys = self.keys
        if not keys:
            return (0.0, 0.0, float(self.Mw), float(self.Mh))
        r = keys[-1].rect
        if t <= keys[0].t:
            r = keys[0].rect
        else:
            for a, b in zip(keys, keys[1:]):
                if t <= b.t:
                    p = 1.0 if b.t <= a.t else (t - a.t) / (b.t - a.t)
                    e = EASES[b.ease](p)
                    r = tuple(x + (y - x) * e for x, y in zip(a.rect, b.rect))
                    break
        x, y, w, h = r
        return (x, y, x + w, y + h)

    def frame(self, t: float, frames: list[Image.Image]) -> Image.Image:
        states = [d.intro_state(t, self.Mh) for d in self.devices]
        if self.bg_dynamic:
            canvas = blur_bg(frames[self.bg_dev], self.Mw, self.Mh)
            full = False
        elif self.bake and all(s is None for s in states):
            canvas = self.base.copy()
            full = True
        else:
            canvas = self.bg.copy()
            full = False
        for i in self.order:
            d, img, st = self.devices[i], frames[i], states[i]
            dy, a = st if st else (0, 1.0)
            if a <= 0:
                continue
            if d.tilted:
                d.draw_tilted(canvas, t, img, dy, a, self.Mh)
                continue
            x, y = d.pos[0], d.pos[1] + dy
            if not full:
                paste_rgba(canvas, d.geo.shadow, (x + d.geo.shadow_off[0], y + d.geo.shadow_off[1]), a)
                paste_rgba(canvas, d.geo.body, (x, y), a)
            mask = d.geo.mask if a >= 1 else d.geo.mask.point(lambda v: round(v * a))
            canvas.paste(img, (x + d.geo.screen[0], y + d.geo.screen[1]), mask)
            for ov, (ox, oy) in d.geo.overlays:
                paste_rgba(canvas, ov, (x + ox, y + oy), a)
        if self.taps:
            self._draw_taps(canvas, t)
        box = self.camera_box(t)
        if self.k == 1 and box == (0.0, 0.0, float(self.Mw), float(self.Mh)):
            out = canvas
        else:
            out = canvas.resize((self.W, self.H), self.resample, box=box, reducing_gap=3.0)
        for T in self.titles:
            a = self.title_alpha(T, t)
            if a > 0:
                paste_rgba(out, T["img"], T["pos"], a)
        return out

    def title_alpha(self, T: dict, t: float) -> float:
        if self.poster:
            return 1.0
        start, until = T["start"], T["until"]
        a = clamp((t - start) / 0.25, 0, 1) if start > 0 else 1.0
        if until is not None:
            a = min(a, clamp((float(until) - t) / 0.3, 0, 1))
        return a


# ------------------------------------------------------------------ outputs

def render_video(sc: Scene, out: Path, workers: int) -> None:
    N = max(1, round(sc.duration * sc.fps))
    readers = {d.i: Reader(d.src, d.frame_size, sc.fps) for d in sc.devices if d.src.video}
    audio_dev = None
    mode = sc.spec.get("audio", "auto")
    if mode not in (False, "none", "off"):
        cands = [d for d in sc.devices if d.src.video and d.src.has_audio]
        if isinstance(mode, int) and not isinstance(mode, bool):
            cands = [d for d in cands if d.i == mode]
        audio_dev = cands[0] if cands else None
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{sc.W}x{sc.H}", "-r", f"{sc.fps:g}", "-i", "-"]
    af = None
    if audio_dev:
        s = audio_dev.src
        cmd += ["-ss", f"{s.t0:.3f}", "-t", f"{s.t1 - s.t0:.3f}", "-i", str(s.path)]
        parts = []
        sp = s.speed
        while sp > 2.0:
            parts.append("atempo=2.0")
            sp /= 2.0
        while sp < 0.5:
            parts.append("atempo=0.5")
            sp /= 0.5
        if abs(sp - 1) > 1e-6:
            parts.append(f"atempo={sp:.4f}")
        if audio_dev.delay > 0:
            ms = round(audio_dev.delay * 1000)
            parts.append(f"adelay={ms}:all=1")
        af = ",".join(parts) or None
    cmd += ["-map", "0:v"] + (["-map", "1:a:0"] if audio_dev else [])
    cmd += ["-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast" if sc.draft else "slow",
            "-crf", "23" if sc.draft else "16", "-profile:v", "high",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-movflags", "+faststart"]
    if audio_dev:
        if af:
            cmd += ["-af", af]
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-t", f"{sc.duration:.3f}", str(out)]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    started = time.time()
    pool = ThreadPoolExecutor(max_workers=workers)
    pending: deque = deque()

    def flush(n_keep: int) -> None:
        while len(pending) > n_keep:
            enc.stdin.write(pending.popleft().result())

    try:
        for n in range(N):
            t = n / sc.fps
            frames = []
            for d in sc.devices:
                img = None
                if d.i in readers and t >= d.delay:
                    img = readers[d.i].next()
                frames.append(img or d.first_m)
            pending.append(pool.submit(lambda t=t, f=frames: sc.frame(t, f).tobytes()))
            flush(workers + 2)
            if n % round(sc.fps * 2) == 0 or n == N - 1:
                el = time.time() - started
                print(f"\r  frame {n + 1}/{N}  ({el:.0f}s)", end="", file=sys.stderr, flush=True)
        flush(0)
    except BrokenPipeError:
        pass
    finally:
        pool.shutdown()
        for r in readers.values():
            r.close()
        if enc.stdin:
            try:
                enc.stdin.close()
            except BrokenPipeError:
                pass
        err = enc.stderr.read().decode(errors="replace") if enc.stderr else ""
        enc.wait()
    print(file=sys.stderr)
    if enc.returncode != 0:
        raise SpecError(f"ffmpeg encode failed: {err.strip()[-500:]}")
    for d in sc.devices:
        if d.i in readers and readers[d.i].count == 0:
            warn(f"devices[{d.i}]: no frames decoded from {d.src.path.name}; showing its first frame")
    print(f"wrote {out}  {sc.W}x{sc.H} {sc.fps:g}fps {sc.duration:.2f}s  "
          f"(internal x{sc.k:.2f}, {time.time() - started:.0f}s{', audio' if audio_dev else ''})")


def render_still(sc: Scene, t: float, out: Path) -> None:
    frames = [d.src.frame_at(t - d.delay).resize(d.frame_size, Image.LANCZOS) if d.src.video else d.first_m
              for d in sc.devices]
    img = sc.frame(t, frames)
    img.save(out, optimize=True)
    print(f"wrote {out}  {img.size[0]}x{img.size[1]}  t={t:g}s  (internal x{sc.k:.2f})")


# ------------------------------------------------------------------ inspect

def activity(src: Source, fps: int = 10):
    """Where on screen things change. Returns (zoom candidates, screen changes, idle
    stretches), in seconds from the trimmed start at speed 1."""
    w0, h0 = src.size
    w = 96 if w0 < h0 else 160
    h = max(2, round(w * h0 / w0 / 2) * 2)
    raw = run(["ffmpeg", "-v", "error", "-ss", f"{src.t0:.3f}", "-t", f"{src.t1 - src.t0:.3f}",
               "-i", str(src.path), "-an", "-vf", f"fps={fps},scale={w}:{h}:flags=area,format=gray",
               "-f", "rawvideo", "-"])
    arr = np.frombuffer(raw, np.uint8)
    n = len(arr) // (w * h)
    if n < 3:
        return [], [], []
    fr = arr[:n * w * h].reshape(n, h, w).astype(np.int16)
    top = round(h * (0.065 if h > w else 0.035))   # status/menu bar: clock and indicators
    diff = np.abs(np.diff(fr, axis=0)) > 16
    diff[:, :top, :] = False
    steps = []
    for i in range(n - 1):
        m = diff[i]
        t = (i + 1) / fps
        cnt = int(m.sum())
        if cnt < 3:
            steps.append((t, "idle", None))
            continue
        pts = np.argwhere(m)
        (y0, x0), (y1, x1) = np.percentile(pts, 2, axis=0), np.percentile(pts, 98, axis=0)
        box = (float(x0) / w, float(y0) / h, float(x1 + 1) / w, float(y1 + 1) / h)
        area = (box[2] - box[0]) * (box[3] - box[1])
        frac = cnt / (w * h)
        steps.append((t, "local" if frac < 0.15 and area < 0.30 else "global", box))

    segs, cur = [], None

    def close(c):
        if not c:
            return
        b = c["boxes"]
        ub = (min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b))
        if c["last"] - c["start"] >= 0.7 and (ub[2] - ub[0]) * (ub[3] - ub[1]) <= 0.35:
            segs.append(dict(start=round(c["start"], 2), end=round(c["last"], 2), box=ub))

    for t, kind, box in steps:
        if kind == "local":
            if cur and t - cur["last"] <= 0.6:
                cur["last"] = t
                cur["boxes"].append(box)
            else:
                close(cur)
                cur = dict(start=t - 1 / fps, last=t, boxes=[box])
        elif kind == "global":
            close(cur)
            cur = None
    close(cur)

    def runs(kind: str, min_len: float):
        out, s = [], None
        for t, k, _ in steps + [(steps[-1][0] + 1 / fps, "end", None)]:
            if k == kind and s is None:
                s = t - 1 / fps
            elif k != kind and s is not None:
                if t - 1 / fps - s >= min_len:
                    out.append((round(s, 2), round(t - 1 / fps, 2)))
                s = None
        return out

    return segs, runs("global", 0.0), runs("idle", 1.5)


def grid(img: Image.Image, step: float, label_every: float) -> Image.Image:
    w, h = img.size
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f = font(max(11, min(w, h) // 32), "Semibold")
    count = round(1 / step)
    for i in range(1, count):
        v = i * step
        major = abs(v / label_every - round(v / label_every)) < 1e-6
        col = (255, 0, 140, 170 if major else 80)
        x, y = round(v * w), round(v * h)
        d.line((x, 0, x, h), fill=col, width=2 if major else 1)
        d.line((0, y, w, y), fill=col, width=2 if major else 1)
        if major:
            for xy, txt in (((x + 3, 3), f"{v:.1f}"), ((3, y + 3), f"{v:.1f}")):
                bb = d.textbbox(xy, txt, font=f)
                d.rectangle((bb[0] - 2, bb[1] - 1, bb[2] + 2, bb[3] + 1), fill=(0, 0, 0, 170))
                d.text(xy, txt, font=f, fill=(255, 255, 255, 255))
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def cmd_inspect(args) -> None:
    src = Source(Path(args.src).expanduser(), args.trim)
    w, h = src.size
    a = w / h
    guess = "iphone/android" if a < 0.62 else ("macbook" if 1.5 <= a <= 1.66 and w >= 2400 else "window")
    print(f"{src.path.name}: {w}x{h} (aspect {a:.3f}) → type {guess}")
    times = [0.0]
    if src.video:
        print(f"  video {src.t1 - src.t0:.2f}s (from {src.t0:.2f} to {src.t1:.2f}), {src.fps:.1f} fps, "
              f"audio: {'yes' if src.has_audio else 'no'}")
        segs, changes, idles = activity(src)
        print("  zoom candidates (a local area changes for a while; seconds from the trimmed start):")
        for s in segs or []:
            x0, y0, x1, y1 = s["box"]
            print(f"    {s['start']:.1f}–{s['end']:.1f}s  focus [{(x0 + x1) / 2:.2f}, {(y0 + y1) / 2:.2f}]  "
                  f"area {x1 - x0:.2f}×{y1 - y0:.2f}")
        if not segs:
            print("    none found")
        if changes:
            print("  whole-screen changes (navigation, scroll): " +
                  ", ".join(f"{s:.1f}–{e:.1f}" if e - s > 0.15 else f"{s:.1f}" for s, e in changes[:40]))
        if idles:
            print("  idle ≥1.5s (nothing moves; trim candidates): " + ", ".join(f"{s:.1f}–{e:.1f}" for s, e in idles))
        n = args.n
        span = src.t1 - src.t0
        times = [src.t0 + span * (i + 0.5) / n for i in range(n)]
    portrait = a < 1
    th = 480 if portrait else round(300 / a * 1.6)
    tw = round(th * a)
    cols = min(len(times), 6 if portrait else 3)
    rows = math.ceil(len(times) / cols)
    lab = 30
    sheet = Image.new("RGB", (cols * (tw + 12) + 12, rows * (th + lab + 12) + 12), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    f = font(20, "Semibold")
    for i, t in enumerate(times):
        img = grab(src.path, t) if src.video else src.first
        img = grid(img.resize((tw, th), Image.LANCZOS), 0.1, 0.2)
        x, y = 12 + (i % cols) * (tw + 12), 12 + (i // cols) * (th + lab + 12)
        sheet.paste(img, (x, y))
        d.text((x, y + th + 4), f"t={t - src.t0:.1f}s" if src.video else src.path.name, font=f, fill=(230, 230, 230))
    out = Path(args.out) if args.out else Path.cwd() / f"{src.path.stem}-inspect.png"
    sheet.save(out)
    print(f"  contact sheet: {out}")


def cmd_frame(args) -> None:
    src = Source(Path(args.src).expanduser())
    img = grab(src.path, args.t) if src.video else src.first
    img.thumbnail((1400, 1400), Image.LANCZOS)
    img = grid(img, 0.05, 0.1)
    out = Path(args.out) if args.out else Path.cwd() / f"{src.path.stem}-t{args.t:.2f}.png"
    img.save(out)
    print(f"wrote {out}  (grid: 0.05 steps, labels every 0.1; focus = [x, y] on this grid)")


def cmd_render(args) -> None:
    spec_path = Path(args.spec).expanduser().resolve()
    spec = load_spec(spec_path)
    base = spec_path.parent
    out = Path(args.out).expanduser() if args.out else base / spec.get("out", spec_path.stem + ".mp4")
    if not out.is_absolute():
        out = (Path.cwd() if args.out else base) / out
    out.parent.mkdir(parents=True, exist_ok=True)
    stills = None
    if args.still is not None:
        stills = [float(x) for x in str(args.still).split(",") if x.strip()]
    elif out.suffix.lower() in (".png", ".jpg", ".jpeg"):
        stills = [float(spec.get("still_t", 0))]
    poster = out.suffix.lower() in (".png", ".jpg", ".jpeg")
    sc = Scene(spec, base, draft=args.draft, still=stills is not None, poster=poster)
    if stills is not None:
        for t in stills:
            p = out if out.suffix.lower() in (".png", ".jpg", ".jpeg") and len(stills) == 1 \
                else out.with_name(f"{out.stem}-t{t:g}.png")
            render_still(sc, t, p)
        return
    if out.suffix.lower() != ".mp4":
        out = out.with_suffix(".mp4")
    render_video(sc, out, args.workers)


def cmd_quick(args) -> None:
    out = Path(args.out).expanduser().resolve()
    spec_path = out.with_suffix(".json")
    base = spec_path.parent
    base.mkdir(parents=True, exist_ok=True)
    devs = []
    for s in args.src:
        p = Path(s).expanduser().resolve()
        d = {"src": os.path.relpath(p, base)}
        if args.type:
            d["type"] = args.type
        if args.color:
            d["color"] = args.color
        devs.append(d)
    spec: dict = {"out": out.name, "format": args.format, "fps": args.fps, "scale": args.scale,
                  "background": args.bg, "layout": args.layout, "devices": devs}
    if args.title:
        spec["title"] = {"text": args.title, "until": 2.5}
    if args.zoom == "auto":
        spec["auto_zoom"] = True
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
    print(f"spec: {spec_path}")
    args.spec, args.out = str(spec_path), None
    cmd_render(args)


def main() -> int:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"error: {tool} not found (brew install ffmpeg)", file=sys.stderr)
            return 2
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inspect", help="facts, activity and a contact sheet with a 0..1 grid")
    p.add_argument("src")
    p.add_argument("--trim", nargs=2, type=float, metavar=("START", "END"))
    p.add_argument("--n", type=int, default=12, help="frames in the contact sheet")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("frame", help="one frame with a fine grid, to read focus points")
    p.add_argument("src")
    p.add_argument("--t", type=float, default=0.0)
    p.add_argument("--out")
    p.set_defaults(fn=cmd_frame)

    def render_opts(p):
        p.add_argument("--draft", action="store_true", help="half size, ≤30 fps, fast encode")
        p.add_argument("--still", help="render PNG frame(s) at these seconds, e.g. 0,2.5,4")
        p.add_argument("--workers", type=int, default=max(2, (os.cpu_count() or 4)))

    p = sub.add_parser("render", help="render a spec")
    p.add_argument("spec")
    p.add_argument("--out")
    render_opts(p)
    p.set_defaults(fn=cmd_render)

    p = sub.add_parser("quick", help="default spec for the sources, written next to --out, then rendered")
    p.add_argument("src", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--type", choices=sorted(TYPES))
    p.add_argument("--color")
    p.add_argument("--format", default="reel")
    p.add_argument("--fps", type=float, default=60)
    p.add_argument("--scale", type=float, default=1)
    p.add_argument("--bg", default="auto")
    p.add_argument("--layout", default="auto")
    p.add_argument("--title")
    p.add_argument("--zoom", choices=["auto", "none"], default="none")
    render_opts(p)
    p.set_defaults(fn=cmd_quick)

    args = ap.parse_args()
    try:
        args.fn(args)
    except SpecError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
