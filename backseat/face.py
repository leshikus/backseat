"""The face, drawn with Pillow: the same shapes, colours and animation as overlay/index.html.

Used by the transparent desktop window. Shapes are in the overlay's 400x460 SVG coordinates and
drawn at twice the size, then scaled down, which gives smooth (anti-aliased) edges.
"""
from __future__ import annotations

import math
import random
import re
import time
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFont

W, H = 400, 460
SS = 2  # supersampling factor

EXPRESSIONS = {
    "neutral":   dict(brow=0,   lift=0,   mouth="M180 314 Q200 322 220 314", blush=.25, eye=1.0),
    "happy":     dict(brow=0,   lift=-4,  mouth="M176 310 Q200 334 224 310", blush=.55, eye=.92),
    "excited":   dict(brow=0,   lift=-9,  mouth="M172 308 Q200 340 228 308", blush=.75, eye=1.08),
    "surprised": dict(brow=0,   lift=-14, mouth="M190 316 Q200 322 210 316", blush=.35, eye=1.14),
    "sad":       dict(brow=-14, lift=-2,  mouth="M180 322 Q200 308 220 322", blush=.15, eye=.86),
    "annoyed":   dict(brow=15,  lift=5,   mouth="M182 318 Q200 314 218 318", blush=.2,  eye=.72),
    "thinking":  dict(brow=6,   lift=-5,  mouth="M186 318 Q200 316 214 312", blush=.2,  eye=.88),
}

HAIR_BACK = "M70 215 C60 70 340 70 330 215 L352 410 C300 440 262 400 262 400 L138 400 C138 400 100 440 48 410 Z"
NECK = "M168 330 h64 v70 c-10 26 -54 26 -64 0 z"
SHIRT = "M110 440 C120 392 170 384 200 384 C230 384 280 392 290 440 L290 460 L110 460 Z"
SKIN = "M100 210 C100 110 300 110 300 210 C300 290 250 352 200 352 C150 352 100 290 100 210 Z"
BANGS = ("M92 214 C84 90 316 90 308 214 C296 176 282 156 262 142 C262 170 244 186 226 190 C236 170 232 152 222 142 "
         "C206 176 170 192 138 192 C150 180 156 164 154 150 C126 164 106 186 92 214 Z")
SHINE = "M132 118 Q200 86 268 118"
NOSE = "M200 280 l-4 9 h7"


def _hex(c: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16), round(255 * alpha)


def path_points(d: str, steps: int = 16) -> list[tuple[float, float]]:
    """Flatten an SVG path (M L H V C Q Z, absolute or relative) into a list of points."""
    tokens = re.findall(r"[MmLlHhVvCcQqZz]|-?\d*\.?\d+", d)
    pts: list[tuple[float, float]] = []
    x = y = 0.0
    start = (0.0, 0.0)
    i, cmd = 0, ""
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                pts.append(start)
                continue
        nums = lambda n: [float(t) for t in tokens[i:i + n]]
        rel = cmd.islower()
        c = cmd.upper()
        if c in "ML":
            nx, ny = nums(2)
            i += 2
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            if c == "M":
                start = (x, y)
                cmd = "l" if rel else "L"  # extra pairs after M are lines
            pts.append((x, y))
        elif c in "HV":
            (v,) = nums(1)
            i += 1
            if c == "H":
                x = x + v if rel else v
            else:
                y = y + v if rel else v
            pts.append((x, y))
        elif c == "C":
            a = nums(6)
            i += 6
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y, a[4] + x, a[5] + y]
            for s in range(1, steps + 1):
                t = s / steps
                u = 1 - t
                pts.append((u ** 3 * x + 3 * u * u * t * a[0] + 3 * u * t * t * a[2] + t ** 3 * a[4],
                            u ** 3 * y + 3 * u * u * t * a[1] + 3 * u * t * t * a[3] + t ** 3 * a[5]))
            x, y = a[4], a[5]
        elif c == "Q":
            a = nums(4)
            i += 4
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
            for s in range(1, steps + 1):
                t = s / steps
                u = 1 - t
                pts.append((u * u * x + 2 * u * t * a[0] + t * t * a[2], u * u * y + 2 * u * t * a[1] + t * t * a[3]))
            x, y = a[2], a[3]
        else:
            i += 1
    return pts


def _s(pts):  # to supersampled pixels
    return [(px * SS, py * SS) for px, py in pts]


def _fill(draw, d, color):
    draw.polygon(_s(path_points(d)), fill=color)


def _stroke(draw, pts, color, width):
    pts = _s(pts)
    w = round(width * SS)
    draw.line(pts, fill=color, width=w, joint="curve")
    for px, py in (pts[0], pts[-1]):  # round caps
        draw.ellipse((px - w / 2, py - w / 2, px + w / 2, py + w / 2), fill=color)


def _ellipse(draw, cx, cy, rx, ry, color):
    draw.ellipse(((cx - rx) * SS, (cy - ry) * SS, (cx + rx) * SS, (cy + ry) * SS), fill=color)


@dataclass
class FaceState:
    """Everything that changes between frames. Updated by the network side, read by the drawing side."""
    expression: str = "neutral"
    caption: str = ""
    look_at_chat: bool = False
    loudness: callable = field(default=lambda: 0.0)  # 0..1, drives the mouth
    chat_side: int = 1


class Face:
    def __init__(self, state: FaceState):
        self.state = state
        self.back = self._layer(lambda d: (_fill(d, HAIR_BACK, _hex("#6b4bd8")), _fill(d, NECK, _hex("#f3cdb8")),
                                           _fill(d, SHIRT, _hex("#2c2748")), _fill(d, SKIN, _hex("#fde0cf"))))
        self.front = self._layer(lambda d: (_fill(d, BANGS, _hex("#7d5cec")),
                                            _stroke(d, path_points(SHINE), _hex("#a48cf5", .7), 8)))
        now = time.monotonic()
        self.blink_start, self.next_blink = -1e9, now + 2.5
        self.gaze, self.target, self.next_glance = [0.0, 0.0], [0.0, 0.0], now + 1.5
        self.open = 0.0
        self.font = self._font(19)

    @staticmethod
    def _layer(paint) -> Image.Image:
        img = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
        paint(ImageDraw.Draw(img))
        return img

    @staticmethod
    def _font(size):
        for name in ("segoeui.ttf", "arial.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                pass
        return ImageFont.load_default()

    def _blink(self, now) -> float:
        t = (now - self.blink_start) * 1000
        if t < 60:
            return 1 - t / 60
        if t < 100:
            return 0.0
        if t < 220:
            return (t - 100) / 120
        return 1.0

    def _update(self, now, expr) -> None:
        if now > self.next_blink:
            self.blink_start, self.next_blink = now, now + 2.2 + random.random() * 3.5
        if self.state.look_at_chat:
            self.target = [self.state.chat_side * .9, .15]
        elif self.state.expression == "thinking":
            self.target = [.55, -.7]
        elif now > self.next_glance:
            self.target = [0, 0] if random.random() < .35 else [(random.random() - .5) * 1.1, (random.random() - .5) * .7]
            self.next_glance = now + 1.2 + random.random() * 2.6
        for k in (0, 1):
            self.gaze[k] += (self.target[k] - self.gaze[k]) * .3
        self.open += (self.state.loudness() - self.open) * .45

    def _eye(self, img, cx, scale_y):
        d = ImageDraw.Draw(img)
        cy = 232
        sy = lambda y: cy + (y - cy) * scale_y
        if scale_y < .25:  # closed: a lash line
            _stroke(d, path_points(f"M{cx - 26} 234 Q{cx} 252 {cx + 26} 234"), _hex("#2c2748"), 6)
            return
        _ellipse(d, cx, cy, 25, 30 * scale_y, _hex("#ffffff"))
        # Iris on its own layer, clipped to the white of the eye.
        iris = Image.new("RGBA", img.size, (0, 0, 0, 0))
        di = ImageDraw.Draw(iris)
        gx, gy = self.gaze[0] * 6, self.gaze[1] * 5
        _ellipse(di, cx + gx, sy(235) + gy, 19, 25 * scale_y, _hex("#19a39b"))
        _ellipse(di, cx + gx, sy(239) + gy, 10, 14 * scale_y, _hex("#123c46"))
        _ellipse(di, cx + 8 + gx, sy(222) + gy, 7, 7 * scale_y, _hex("#ffffff"))
        mask = Image.new("L", img.size, 0)
        _ellipse(ImageDraw.Draw(mask), cx, cy, 25, 30 * scale_y, 255)
        img.paste(iris, (0, 0), Image.composite(iris.getchannel("A"), Image.new("L", img.size, 0), mask))
        lash = [(x, sy(y)) for x, y in path_points(f"M{cx - 28} 216 Q{cx} 190 {cx + 28} 216")]
        _stroke(d, lash, _hex("#2c2748"), 7)

    def frame(self) -> Image.Image:
        """One frame: the face plus the caption box, at supersampled size with a transparent background."""
        now = time.monotonic()
        expr = EXPRESSIONS.get(self.state.expression, EXPRESSIONS["neutral"])
        self._update(now, expr)
        img = self.back.copy()
        # Semi-transparent shapes go on their own layer and are blended in: drawing them straight onto
        # the face would replace the skin with see-through pink and let the desktop show through.
        cheeks = Image.new("RGBA", img.size, (0, 0, 0, 0))
        dc = ImageDraw.Draw(cheeks)
        blush = _hex("#ff7f9c", expr["blush"])
        _ellipse(dc, 136, 268, 20, 10, blush)
        _ellipse(dc, 264, 268, 20, 10, blush)
        img.alpha_composite(cheeks)
        d = ImageDraw.Draw(img)
        scale_y = expr["eye"] * self._blink(now)
        self._eye(img, 150, scale_y)
        self._eye(img, 250, scale_y)
        for cx, sign in ((150, 1), (250, -1)):
            base = "M126 186 Q150 174 174 184" if cx == 150 else "M226 184 Q250 174 274 186"
            a = math.radians(expr["brow"] * sign)
            pts = [(cx + (x - cx) * math.cos(a) - (y - 182) * math.sin(a),
                    182 + (x - cx) * math.sin(a) + (y - 182) * math.cos(a) + expr["lift"]) for x, y in path_points(base)]
            _stroke(d, pts, _hex("#4a33a0"), 6)
        _stroke(d, path_points(NOSE), _hex("#dba58d"), 3)
        if self.open > .06:
            _ellipse(d, 200, 316, 19 - self.open * 4, 5 + self.open * 19, _hex("#7c2440"))
            _ellipse(d, 200, 318 + self.open * 13, 11, 4, _hex("#f0788f"))
        else:
            _stroke(d, path_points(expr["mouth"]), _hex("#a8405a"), 5)
        img.alpha_composite(self.front)
        bob = math.sin(now / .9) * 1.5 + self.open * 2.5
        return img, bob

    def caption_box(self, width_px: int) -> Image.Image | None:
        text = self.state.caption.strip()
        if not text:
            return None
        d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        lines, line = [], ""
        for word in text.split():
            trial = f"{line} {word}".strip()
            if d.textlength(trial, font=self.font) > width_px - 40 and line:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
        lh = 25
        box_w = int(max(d.textlength(l, font=self.font) for l in lines)) + 36
        box = Image.new("RGBA", (box_w, lh * len(lines) + 20), (0, 0, 0, 0))
        bd = ImageDraw.Draw(box)
        bd.rounded_rectangle((0, 0, box.width - 1, box.height - 1), radius=14, fill=(20, 16, 34, 220))
        for n, l in enumerate(lines):
            bd.text((box.width / 2, 10 + n * lh + lh / 2), l, font=self.font, fill=(255, 255, 255, 255), anchor="mm")
        return box
