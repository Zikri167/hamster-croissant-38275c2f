#!/usr/bin/env python3
"""Wordless comic: a determined hamster hauls a giant croissant home.

Standard library only (no Pillow): a small span-fill rasterizer renders
the scene at 2x, box-downsamples to 1024x1024 and writes one PNG,
entry.png, into $MAKEFUN_OUTPUT_DIR (or the current directory).
No text anywhere in the picture.
"""
import math
import os
import struct
import zlib

S = 2                       # supersample factor
W = H = 1024
N = W * S                   # render size

INK = (92, 52, 24)          # warm brown outline
INK_SOFT = (122, 74, 38)


# ---------------------------------------------------------------- rasterizer
class Canvas:
    """RGB pixel buffer with scanline-span fills and alpha blending."""

    def __init__(self, size):
        self.n = size
        self.buf = bytearray(size * size * 3)
        self.clip = None    # optional per-row list of (x0, x1) intervals
        self._tables = {}

    # -- low level ------------------------------------------------------
    def _blend_table(self, colour, alpha):
        key = (colour, alpha)
        tab = self._tables.get(key)
        if tab is None:
            inv = 255 - alpha
            tab = tuple(bytes((c * alpha + v * inv + 127) // 255
                              for v in range(256)) for c in colour)
            self._tables[key] = tab
        return tab

    def _span_raw(self, y, x0, x1, colour, alpha):
        if x1 <= x0 or y < 0 or y >= self.n:
            return
        x0 = max(0, x0)
        x1 = min(self.n, x1)
        if x1 <= x0:
            return
        i0 = (y * self.n + x0) * 3
        i1 = (y * self.n + x1) * 3
        if alpha >= 255:
            self.buf[i0:i1] = bytes(colour) * (x1 - x0)
        elif alpha > 0:
            # per-channel affine map via bytes.translate (C speed)
            for c, tab in enumerate(self._blend_table(colour, alpha)):
                self.buf[i0 + c:i1:3] = bytes(self.buf[i0 + c:i1:3]).translate(tab)

    def span(self, y, x0, x1, colour, alpha=255):
        """Fill render-space span [x0, x1) on row y, honouring the clip."""
        if self.clip is None:
            self._span_raw(y, x0, x1, colour, alpha)
        elif 0 <= y < self.n:
            for cx0, cx1 in self.clip[y]:
                self._span_raw(y, max(x0, cx0), min(x1, cx1), colour, alpha)

    # -- shapes (all coordinates in 1024-space) -------------------------
    def rect(self, b, fill):
        x0, y0, x1, y1 = (int(round(v * S)) for v in b)
        for y in range(y0, y1):
            self.span(y, x0, x1, fill[:3], fill[3] if len(fill) > 3 else 255)

    def _ellipse_rows(self, cx, cy, rx, ry):
        """Yield (y, x0, x1) render-space spans of an axis-aligned ellipse."""
        cx, cy, rx, ry = cx * S, cy * S, rx * S, ry * S
        if rx <= 0 or ry <= 0:
            return
        for y in range(int(math.floor(cy - ry)), int(math.ceil(cy + ry))):
            t = (y + 0.5 - cy) / ry
            if -1.0 < t < 1.0:
                dx = rx * math.sqrt(1.0 - t * t)
                yield y, int(round(cx - dx)), int(round(cx + dx))

    def ellipse(self, b, fill=None, outline=None, width=1):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        self.ellipse_c(cx, cy, rx, ry, fill, outline, width)

    def ellipse_c(self, cx, cy, rx, ry, fill=None, outline=None, width=1):
        if outline is not None and fill is None:
            inner = {(y): (x0, x1) for y, x0, x1 in
                     self._ellipse_rows(cx, cy, rx - width, ry - width)}
            for y, x0, x1 in self._ellipse_rows(cx, cy, rx, ry):
                ix = inner.get(y)
                if ix is None:
                    self.span(y, x0, x1, outline[:3],
                              outline[3] if len(outline) > 3 else 255)
                else:
                    a = outline[3] if len(outline) > 3 else 255
                    self.span(y, x0, ix[0], outline[:3], a)
                    self.span(y, ix[1], x1, outline[:3], a)
            return
        if outline is not None:
            for y, x0, x1 in self._ellipse_rows(cx, cy, rx, ry):
                self.span(y, x0, x1, outline[:3],
                          outline[3] if len(outline) > 3 else 255)
            rx, ry = rx - width, ry - width
        if fill is not None:
            a = fill[3] if len(fill) > 3 else 255
            for y, x0, x1 in self._ellipse_rows(cx, cy, rx, ry):
                self.span(y, x0, x1, fill[:3], a)

    def circle(self, cx, cy, r, fill=None, outline=None, width=1):
        self.ellipse_c(cx, cy, r, r, fill, outline, width)

    def _rot_rows(self, cx, cy, rx, ry, angle_deg):
        """Spans of an ellipse rotated angle_deg CCW (Pillow convention)."""
        a = math.radians(angle_deg)
        ca, sa = math.cos(a), math.sin(a)
        cx, cy, rx, ry = cx * S, cy * S, rx * S, ry * S
        if rx <= 0 or ry <= 0:
            return
        ey = math.sqrt((rx * sa) ** 2 + (ry * ca) ** 2)
        A = (ca / rx) ** 2 + (sa / ry) ** 2
        for y in range(int(math.floor(cy - ey)), int(math.ceil(cy + ey))):
            dy = y + 0.5 - cy
            B = 2.0 * dy * sa * ca * (1.0 / ry ** 2 - 1.0 / rx ** 2)
            C = dy * dy * ((sa / rx) ** 2 + (ca / ry) ** 2) - 1.0
            disc = B * B - 4.0 * A * C
            if disc <= 0:
                continue
            root = math.sqrt(disc)
            yield (y, int(round(cx + (-B - root) / (2 * A))),
                   int(round(cx + (-B + root) / (2 * A))))

    def rot_ellipse(self, cx, cy, rx, ry, angle, fill=None, outline=None,
                    width=1):
        if outline is not None and fill is None:
            inner = {y: (x0, x1) for y, x0, x1 in
                     self._rot_rows(cx, cy, rx - width, ry - width, angle)}
            a = outline[3] if len(outline) > 3 else 255
            for y, x0, x1 in self._rot_rows(cx, cy, rx, ry, angle):
                ix = inner.get(y)
                if ix is None:
                    self.span(y, x0, x1, outline[:3], a)
                else:
                    self.span(y, x0, ix[0], outline[:3], a)
                    self.span(y, ix[1], x1, outline[:3], a)
            return
        if outline is not None:
            a = outline[3] if len(outline) > 3 else 255
            for y, x0, x1 in self._rot_rows(cx, cy, rx, ry, angle):
                self.span(y, x0, x1, outline[:3], a)
            rx, ry = rx - width, ry - width
        if fill is not None:
            a = fill[3] if len(fill) > 3 else 255
            for y, x0, x1 in self._rot_rows(cx, cy, rx, ry, angle):
                self.span(y, x0, x1, fill[:3], a)

    def polygon(self, pts, fill=None, outline=None, width=1):
        if fill is not None:
            p = [(x * S, y * S) for x, y in pts]
            ys = [q[1] for q in p]
            a = fill[3] if len(fill) > 3 else 255
            edges = list(zip(p, p[1:] + p[:1]))
            for y in range(int(math.floor(min(ys))), int(math.ceil(max(ys)))):
                yc = y + 0.5
                xs = []
                for (x0, y0), (x1, y1) in edges:
                    if (y0 <= yc < y1) or (y1 <= yc < y0):
                        xs.append(x0 + (yc - y0) * (x1 - x0) / (y1 - y0))
                xs.sort()
                for i in range(0, len(xs) - 1, 2):
                    self.span(y, int(round(xs[i])), int(round(xs[i + 1])),
                              fill[:3], a)
        if outline is not None:
            self.line(list(pts) + [pts[0]], outline, width)

    def line(self, pts, colour, width=1):
        """Thick polyline: segment quads plus round joints/caps."""
        r = width / 2.0
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            dx, dy = x1 - x0, y1 - y0
            ln = math.hypot(dx, dy)
            if ln < 1e-9:
                continue
            nx, ny = -dy / ln * r, dx / ln * r
            self.polygon([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
                          (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)], fill=colour)
        # round joints/caps only for opaque strokes: with alpha they
        # double-blend into dark beads along the stroke
        if len(colour) < 4 or colour[3] >= 255:
            for x, y in pts:
                self.circle(x, y, r, fill=colour)

    def _rrect_span(self, b, rad, y):
        """Render-space x-interval of a rounded rect on render row y."""
        x0, y0, x1, y1 = (v * S for v in b)
        rad = min(rad * S, (x1 - x0) / 2, (y1 - y0) / 2)
        yc = y + 0.5
        if yc < y0 or yc >= y1:
            return None
        inset = 0.0
        for edge in (y0 + rad, y1 - rad):
            d = abs(yc - edge)
            if (yc < y0 + rad and edge == y0 + rad) or \
               (yc > y1 - rad and edge == y1 - rad):
                inset = max(inset, rad - math.sqrt(max(0.0, rad * rad - d * d)))
        return int(round(x0 + inset)), int(round(x1 - inset))

    def rrect(self, b, rad, fill=None, outline=None, width=1):
        y0, y1 = int(math.floor(b[1] * S)), int(math.ceil(b[3] * S))
        if outline is not None and fill is None:
            inner_b = (b[0] + width, b[1] + width, b[2] - width, b[3] - width)
            a = outline[3] if len(outline) > 3 else 255
            for y in range(y0, y1):
                outer = self._rrect_span(b, rad, y)
                if outer is None:
                    continue
                inner = self._rrect_span(inner_b, max(0, rad - width), y)
                if inner is None:
                    self.span(y, outer[0], outer[1], outline[:3], a)
                else:
                    self.span(y, outer[0], inner[0], outline[:3], a)
                    self.span(y, inner[1], outer[1], outline[:3], a)
            return
        if outline is not None:
            a = outline[3] if len(outline) > 3 else 255
            for y in range(y0, y1):
                sp = self._rrect_span(b, rad, y)
                if sp:
                    self.span(y, sp[0], sp[1], outline[:3], a)
            b = (b[0] + width, b[1] + width, b[2] - width, b[3] - width)
            rad = max(0, rad - width)
            y0, y1 = int(math.floor(b[1] * S)), int(math.ceil(b[3] * S))
        if fill is not None:
            a = fill[3] if len(fill) > 3 else 255
            for y in range(y0, y1):
                sp = self._rrect_span(b, rad, y)
                if sp:
                    self.span(y, sp[0], sp[1], fill[:3], a)

    def arc(self, b, start, end, colour, width=1):
        """Thick elliptical arc; angles in degrees, 0 = east, clockwise."""
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        steps = max(8, int(abs(end - start) / 3))
        pts = []
        for i in range(steps + 1):
            a = math.radians(start + (end - start) * i / steps)
            pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
        self.line(pts, colour, width)

    def soft_ellipse(self, cx, cy, rx, ry, colour, alpha, steps=22):
        """Blurred ellipse approximated by nested translucent ellipses."""
        per = max(1, int(round(alpha / steps)))
        for i in range(steps, 0, -1):
            f = i / steps
            self.ellipse_c(cx, cy, rx * f, ry * f,
                           fill=colour + (per,))


def shadow(cv, cx, cy, rx, ry, alpha=70):
    cv.soft_ellipse(cx, cy, rx + 12, ry + 10, (70, 35, 10), alpha)


def glow(cv, cx, cy, r, colour=(255, 205, 110), alpha=90):
    cv.soft_ellipse(cx, cy, r + 40, r + 40, colour, alpha, steps=26)


# ---------------------------------------------------------------- background
def kitchen(cv, counter_y=762):
    # warm plaster wall
    for i in range(H):
        t = i / H
        c = (int(252 - 26 * t), int(231 - 34 * t), int(196 - 40 * t))
        cv.rect((0, i, W, i + 1), c)
    # sage tile backsplash band
    tile_top = counter_y - 262
    cv.rect((0, tile_top, W, counter_y), (168, 190, 168))
    for x in range(0, W + 1, 86):
        cv.line([(x, tile_top), (x, counter_y)], (146, 170, 148), 3)
    for y in (tile_top + 66, tile_top + 132, tile_top + 198):
        cv.line([(0, y), (W, y)], (146, 170, 148), 3)
    for x in range(43, W, 86):                      # soft tile sheen
        for y in (tile_top + 33, tile_top + 99, tile_top + 165, tile_top + 231):
            cv.ellipse((x - 26, y - 16, x + 26, y + 16), fill=(178, 200, 178))
    # window, top-left, evening blue with a crescent moon (no text)
    cv.rrect((58, 62, 330, 372), 26, fill=(255, 248, 232), outline=INK_SOFT, width=7)
    cv.rrect((80, 84, 308, 350), 18, fill=(86, 110, 158))
    for sx, sy, sr in [(120, 130, 5), (180, 105, 4), (262, 150, 5), (140, 215, 4),
                       (285, 245, 4), (205, 300, 5), (110, 300, 4)]:
        cv.circle(sx, sy, sr, fill=(255, 240, 190))
    cv.circle(238, 140, 34, fill=(255, 232, 160))
    cv.circle(256, 128, 30, fill=(86, 110, 158))
    cv.polygon([(80, 350), (150, 268), (215, 322), (262, 282), (308, 330),
                (308, 350)], fill=(64, 86, 128))
    cv.line([(194, 84), (194, 350)], (255, 248, 232), 10)
    cv.line([(80, 217), (308, 217)], (255, 248, 232), 10)
    # shelf with jars, top-right
    cv.rrect((648, 300, 968, 324), 8, fill=(166, 108, 62), outline=INK_SOFT, width=5)
    for jx, jw, jh, jc in [(676, 62, 96, (232, 150, 96)), (762, 52, 74, (196, 120, 84)),
                           (838, 66, 108, (240, 196, 120))]:
        cv.rrect((jx, 300 - jh, jx + jw, 300), 14, fill=jc, outline=INK_SOFT, width=5)
        cv.rrect((jx - 4, 300 - jh - 18, jx + jw + 4, 300 - jh + 4), 8,
                 fill=(146, 92, 52), outline=INK_SOFT, width=4)
        cv.ellipse((jx + 10, 300 - jh + 16, jx + 26, 300 - 18),
                   fill=(255, 255, 255))
    # hanging lamp glow, upper middle-right
    cv.line([(560, 0), (560, 92)], INK_SOFT, 6)
    cv.polygon([(500, 168), (620, 168), (584, 92), (536, 92)],
               fill=(214, 96, 72), outline=INK, width=6)
    cv.circle(560, 176, 17, fill=(255, 226, 150), outline=INK_SOFT, width=4)
    glow(cv, 560, 190, 210, alpha=55)
    # string of warm bulbs across the top wall
    for gx0, gx1, sag in [(330, 560, 44), (560, 800, 44), (800, 1024, 40)]:
        pts = [(gx0 + (gx1 - gx0) * i / 24,
                26 + sag * math.sin(math.pi * i / 24)) for i in range(25)]
        cv.line(pts, INK_SOFT, 4)
        for i in range(1, 6):
            bx = gx0 + (gx1 - gx0) * i / 6
            by = 26 + sag * math.sin(math.pi * i / 6)
            cv.circle(bx, by + 13, 10, fill=(255, 214, 130),
                      outline=INK_SOFT, width=3)
    # wooden counter
    cv.rect((0, counter_y, W, H), (196, 138, 82))
    cv.rect((0, counter_y, W, counter_y + 26), (222, 168, 106))
    cv.line([(0, counter_y + 26), (W, counter_y + 26)], INK_SOFT, 5)
    for gy in (counter_y + 84, counter_y + 150, counter_y + 220, counter_y + 288):
        pts = [(x, gy + 7 * math.sin(x / 130.0 + gy)) for x in range(0, W + 1, 64)]
        cv.line(pts, (172, 114, 64), 5)
    # cabinet doors on the counter front
    for dx0 in (36, 372, 708):
        cv.rrect((dx0, counter_y + 52, dx0 + 280, H - 30), 18,
                 fill=(188, 130, 78), outline=INK_SOFT, width=5)
        cv.rrect((dx0 + 24, counter_y + 76, dx0 + 256, H - 54), 14,
                 outline=(164, 110, 62), width=4)
        cv.circle(dx0 + 140, counter_y + 88, 10, fill=(120, 76, 40),
                  outline=INK, width=4)


# ---------------------------------------------------------------- croissant
def croissant(cv, cx, base_y, width=492):
    """Giant croissant in classic side profile, flat on the counter.

    Seven plump pastry lobes in a row -- fattest in the middle, shrinking
    toward both ends -- finished with tapered horns whose points curl
    down and touch the counter. Every lobe sits on base_y, so the whole
    underside makes contact: no arch, no legs. Curved seams bow toward
    the middle, following each lobe's bulge. Returns (anchor, wraps),
    the rope being lashed around the right-hand end.
    """
    k = width / 492.0

    def X(dx):
        return cx + dx * k

    def Y(dy):
        return base_y + dy * k

    # (centre offset, half-width, half-height) per lobe; bottom = base_y
    lobes = [(0, 84, 100), (-80, 63, 85), (80, 63, 85),
             (-148, 49, 65), (148, 49, 65), (-202, 35, 45), (202, 35, 45)]
    horn = [(168, -84), (204, -80), (234, -56), (258, -26),
            (256, -6), (234, -3), (198, -9), (168, -34)]

    shadow(cv, cx, Y(7), 260 * k, 17 * k, alpha=130)       # contact shadow

    # silhouette clip intervals, one merged list per render row
    clip = [[] for _ in range(N)]
    for dx, rx, ry in lobes:
        for y, x0, x1 in cv._ellipse_rows(X(dx), Y(-ry), rx * k, ry * k):
            if 0 <= y < N:
                clip[y].append((x0, x1))
    for y in range(int(round(Y(-42) * S)), int(round(base_y * S))):
        if 0 <= y < N:
            clip[y].append((int(round(X(-228) * S)), int(round(X(228) * S))))
    for sgn in (-1, 1):                                    # tapered horn tips
        p = [(X(sgn * px) * S, Y(py) * S) for px, py in horn]
        ys = [q[1] for q in p]
        edges = list(zip(p, p[1:] + p[:1]))
        for y in range(int(math.floor(min(ys))), int(math.ceil(max(ys)))):
            if not 0 <= y < N:
                continue
            yc = y + 0.5
            xs = []
            for (x0, y0), (x1, y1) in edges:
                if (y0 <= yc < y1) or (y1 <= yc < y0):
                    xs.append(x0 + (yc - y0) * (x1 - x0) / (y1 - y0))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                clip[y].append((int(round(xs[i])), int(round(xs[i + 1]))))
    for y in range(N):                                     # merge intervals
        iv = sorted(clip[y])
        merged = []
        for x0, x1 in iv:
            if merged and x0 <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
            else:
                merged.append((x0, x1))
        clip[y] = merged

    # brown outline rim: silhouette grown by ~6px, body painted over it
    e = 6 * k
    for dx, rx, ry in lobes:
        cv.ellipse_c(X(dx), Y(-ry), (rx + e) * k, (ry + e) * k, fill=INK)
    cv.rect((X(-228) - e, Y(-42), X(228) + e, base_y + e), INK)
    for sgn in (-1, 1):
        cv.polygon([(X(sgn * px), Y(py)) for px, py in horn],
                   fill=INK, outline=INK, width=2 * e)

    cv.clip = clip
    top = int(Y(-215))
    for yy in range(top, int(base_y + 8)):                  # buttery gradient
        f = (yy - top) / max(1.0, (base_y + 8 - top))
        c = (int(254 - 42 * f), int(221 - 80 * f), int(148 - 84 * f))
        cv.rect((0, yy, W, yy + 1), c)

    # lobe shading, outermost first so the fat middle ends up brightest;
    # each lobe leans its top toward the middle, like rolled dough
    for dx, rx, ry in sorted(lobes, key=lambda L: -abs(L[0])):
        sgn = (dx > 0) - (dx < 0)
        tint = (255, 226, 158, 95) if dx == 0 else \
            ((255, 216, 142, 60) if abs(dx) in (80, 202) else (206, 132, 52, 66))
        cv.rot_ellipse(X(dx), Y(-ry), rx * k, ry * k, sgn * 11, fill=tint)
        cv.rot_ellipse(X(dx - sgn * 7), Y(-ry * 1.30), rx * 0.54 * k,
                       ry * 0.42 * k, sgn * 11, fill=(255, 240, 192, 112))
        cv.rot_ellipse(X(dx), Y(-ry * 0.30), rx * 0.82 * k,
                       ry * 0.30 * k, sgn * 11, fill=(168, 96, 38, 62))
        pts = []                                            # one flaky top arc
        for j in range(13):
            a = math.radians(200 + 140 * j / 12)
            pts.append((X(dx + rx * 0.66 * math.cos(a)),
                        Y(-ry + ry * 0.66 * math.sin(a))))
        cv.line(pts, (190, 118, 46, 105), max(3, 4 * k))
    for sgn in (-1, 1):                                    # toasted horns
        cv.polygon([(X(sgn * px), Y(py)) for px, py in horn],
                   fill=(198, 118, 50, 105))
        cv.line([(X(sgn * 196), Y(-66)), (X(sgn * 226), Y(-46)),
                 (X(sgn * 244), Y(-26))], (255, 232, 170, 150), max(3, 6 * k))

    def top_dy(dx):
        """Highest silhouette point (as dy) above a given offset."""
        best = -6.0
        for lx, rx, ry in lobes:
            if abs(dx - lx) < rx:
                best = min(best, -ry - ry * math.sqrt(1 - ((dx - lx) / rx) ** 2))
        return best

    sheen = [(X(dx), Y(top_dy(dx) + 17)) for dx in range(-234, 235, 13)]
    cv.line(sheen, (255, 242, 196, 125), max(5, 12 * k))   # sheen on the backs
    cv.line([(X(-232), Y(-15)), (X(232), Y(-15))],
            (156, 86, 32, 105), max(8, 24 * k))             # toasted underside

    def seam(bx, top_dy_at, bow=21):
        """Curved divider from the top valley down to the base, bowing
        toward the middle so it hugs the lobe beside it."""
        sgn = 1 if bx > 0 else -1
        pts = []
        for j in range(15):
            f = j / 14
            pts.append((X(bx - sgn * (bow * math.sin(math.pi * f) + 7 * f)),
                        Y(top_dy_at + (-15 - top_dy_at) * f)))
        return pts

    for bx, tdy in [(42, -180), (116, -150), (180, -112)]:
        for sgn in (-1, 1):
            curve = seam(sgn * bx, tdy, bow=27)
            cv.line(curve, (142, 76, 26, 165), max(4, 10 * k))        # valley
            cv.line([(x + sgn * 12 * k, y) for x, y in curve],
                    (255, 232, 170, 160), max(3, 7 * k))              # lit lip
    for sgn in (-1, 1):                                    # horn segment seam
        curve = seam(sgn * 228, -66, bow=10)
        cv.line(curve, (142, 76, 26, 150), max(3, 8 * k))
        cv.line([(x + sgn * 10 * k, y) for x, y in curve],
                (255, 232, 170, 130), max(3, 5 * k))
    cv.clip = None
    wraps = [seam(184, -100, bow=14), seam(210, -84, bow=11)]
    return (X(197), Y(-50)), wraps


# ---------------------------------------------------------------- hamster
def hamster(cv, cx, cy, s=1.0, lean=14):
    """Big determined hamster leaning into the pull (toward +x).
    Every shape is placed through a rotation of `lean` degrees about
    (cx, cy) -- positive is counter-clockwise, as in Pillow."""
    fur = (238, 164, 84)
    fur_dark = (214, 128, 58)
    cream = (255, 240, 214)
    a = math.radians(lean)
    ca, sa = math.cos(a), math.sin(a)

    def P(x, y):
        dx, dy = x - cx, y - cy
        return (cx + dx * ca + dy * sa, cy - dx * sa + dy * ca)

    def ell(b, fill=None, outline=None, width=1):
        ex, ey = P((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        cv.rot_ellipse(ex, ey, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2, lean,
                       fill=fill, outline=outline, width=width)

    def circ(x, y, r, fill=None, outline=None, width=1):
        px, py = P(x, y)
        cv.circle(px, py, r, fill=fill, outline=outline, width=width)

    def line(pts, colour, width=1):
        cv.line([P(x, y) for x, y in pts], colour, width)

    def rot_ell(x, y, rx, ry, angle, fill=None, outline=None, width=1):
        px, py = P(x, y)
        cv.rot_ellipse(px, py, rx, ry, angle + lean,
                       fill=fill, outline=outline, width=width)

    def rrect(b, rad, fill=None, outline=None, width=1):
        # rounded-rect outline sampled as a polygon, then rotated
        pts = []
        for ccx, ccy, a0 in [(b[2] - rad, b[1] + rad, -90), (b[2] - rad, b[3] - rad, 0),
                             (b[0] + rad, b[3] - rad, 90), (b[0] + rad, b[1] + rad, 180)]:
            for i in range(7):
                t = math.radians(a0 + 90 * i / 6)
                pts.append((ccx + rad * math.cos(t), ccy + rad * math.sin(t)))
        pts = [P(x, y) for x, y in pts]
        if fill is not None:
            cv.polygon(pts, fill=fill)
        if outline is not None:
            cv.line(pts + [pts[0]], outline, width)

    def arc(b, start, end, colour, width=1):
        ex, ey = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        rx, ry = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        steps = max(8, int(abs(end - start) / 3))
        pts = []
        for i in range(steps + 1):
            t = math.radians(start + (end - start) * i / steps)
            pts.append(P(ex + rx * math.cos(t), ey + ry * math.sin(t)))
        cv.line(pts, colour, width)

    # back foot dug in behind, heel skidding toward the croissant
    rot_ell(cx - 100 * s, cy + 126 * s, 60 * s, 26 * s, 24,
            fill=fur_dark, outline=INK, width=6)
    for tx, ty in [(-52, 114), (-26, 128), (0, 138)]:
        circ(cx + (-104 + tx) * s, cy + ty * s, 13 * s, fill=(255, 205, 190),
             outline=INK, width=4)
    # body: plump pear leaning forward
    rot_ell(cx - 8 * s, cy + 26 * s, 128 * s, 118 * s, -lean,
            fill=fur, outline=INK, width=7)
    rot_ell(cx + 34 * s, cy + 78 * s, 62 * s, 58 * s, -lean, fill=cream)
    # saddle patch
    rot_ell(cx - 62 * s, cy - 34 * s, 62 * s, 52 * s, -lean - 12, fill=fur_dark)
    # front foot braced ahead, planted flat on the counter
    rot_ell(cx + 100 * s, cy + 98 * s, 56 * s, 25 * s, 8,
            fill=fur_dark, outline=INK, width=6)
    for tx in (0, 30, 58):
        circ(cx + (122 + tx) * s, cy + 108 * s, 13 * s, fill=(255, 205, 190),
             outline=INK, width=4)
    # ears (behind head)
    for ex, ey in [(cx - 66 * s, cy - 128 * s), (cx + 58 * s, cy - 140 * s)]:
        circ(ex, ey, 40 * s, fill=fur_dark, outline=INK, width=6)
        circ(ex, ey + 4 * s, 22 * s, fill=(255, 190, 178))
    # head: big, cheeks stuffed
    circ(cx + 6 * s, cy - 62 * s, 104 * s, fill=fur, outline=INK, width=7)
    circ(cx - 66 * s, cy - 26 * s, 52 * s, fill=cream)          # cheek pouch L
    circ(cx + 78 * s, cy - 26 * s, 52 * s, fill=cream)          # cheek pouch R
    ell((cx - 52 * s, cy - 66 * s, cx + 64 * s, cy + 34 * s), fill=cream)
    # head tuft
    for dx, dy in [(-16, -168), (8, -178), (32, -166)]:
        line([(cx + dx * s, cy + (dy + 26) * s),
              (cx + (dx + 8) * s, cy + dy * s)], INK, 7)
    # determined brows, angled down toward nose
    line([(cx - 66 * s, cy - 118 * s), (cx - 16 * s, cy - 96 * s)], INK, 11)
    line([(cx + 78 * s, cy - 118 * s), (cx + 28 * s, cy - 96 * s)], INK, 11)
    # eyes: focused, looking toward destination (+x)
    for ex in (cx - 40 * s, cx + 52 * s):
        ell((ex - 17 * s, cy - 94 * s, ex + 17 * s, cy - 52 * s),
            fill=(52, 30, 16))
        circ(ex + 7 * s, cy - 82 * s, 6 * s, fill=(255, 255, 255))
    # nose + straining mouth with buck teeth
    ell((cx - 4 * s, cy - 46 * s, cx + 24 * s, cy - 26 * s),
        fill=(240, 130, 140), outline=INK, width=4)
    arc((cx - 34 * s, cy - 44 * s, cx + 46 * s, cy + 8 * s), 25, 155, INK, 7)
    rrect((cx - 8 * s, cy - 14 * s, cx + 28 * s, cy + 22 * s), 7,
          fill=(255, 255, 255), outline=INK, width=5)
    line([(cx + 10 * s, cy - 14 * s), (cx + 10 * s, cy + 22 * s)], INK, 4)
    # blush + whiskers (kept inside frame)
    ell((cx - 108 * s, cy - 44 * s, cx - 62 * s, cy - 16 * s),
        fill=(250, 168, 140))
    ell((cx + 84 * s, cy - 44 * s, cx + 128 * s, cy - 16 * s),
        fill=(250, 168, 140))
    for sgn in (-1, 1):
        for wy, tilt in [(-34, -10), (-22, 2), (-10, 14)]:
            line([(cx + sgn * 44 * s, cy + wy * s),
                  (cx + sgn * 128 * s, cy + (wy + tilt) * s)], INK_SOFT, 4)
    # arms reaching back (-x), elbows bent, both paws hauling on the rope
    for pts, acol in [([(-28, -6), (-78, 40), (-132, 14)], fur_dark),
                      ([(-20, 48), (-70, 86), (-120, 54)], fur)]:
        arm = [(cx + ax * s, cy + ay * s) for ax, ay in pts]
        line(arm, INK, 46)
        line(arm, acol, 34)
        circ(arm[1][0], arm[1][1], 18 * s, fill=acol)   # rounded elbow
    for px, py in [(-138, 12), (-126, 52)]:
        circ(cx + px * s, cy + py * s, 21 * s, fill=cream, outline=INK, width=6)
        for fy in (-9, 2, 13):                       # fingers wrapped on rope
            line([(cx + (px - 14) * s, cy + (py + fy) * s),
                  (cx + (px + 8) * s, cy + (py + fy - 5) * s)], INK_SOFT, 4)
    # sweat drops flying off (unrotated, as before)
    for dx, dy, r, ang in [(-128, -150, 15, -30), (-84, -196, 12, -12),
                           (96, -196, 13, 18), (146, -140, 16, 34),
                           (30, -222, 11, 4)]:
        px, py = cx + dx * s, cy + dy * s
        drop = [(px, py - r * 1.7), (px + r * 0.85, py + r * 0.5),
                (px, py + r), (px - r * 0.85, py + r * 0.5)]
        cv.polygon(drop, fill=(140, 205, 245), outline=(70, 130, 180), width=4)
    return (cx - 150 * s, cy + 22 * s)      # paw / rope grip anchor


def rope(cv, pts, wraps):
    """One thick taut hauling rope: lashings around the croissant horn,
    then a heavy strand running up to the hamster paws."""
    # deep teal, so the strand pops against the golden pastry and fur
    for curve in wraps:                                     # lashings on horn
        cv.line(curve, (20, 88, 92), 23)
        cv.line(curve, (44, 150, 152), 15)
        cv.line([(x - 4, y) for x, y in curve], (140, 214, 206), 5)
    cv.line(pts, (20, 88, 92), 31)
    cv.line(pts, (44, 150, 152), 22)
    cv.line([(x, y - 6) for x, y in pts], (140, 214, 206), 7)
    a, b = pts[0], pts[1]
    for k in range(3):                                      # twist ticks
        t = 0.22 + 0.26 * k
        x = a[0] + (b[0] - a[0]) * t
        y = a[1] + (b[1] - a[1]) * t
        cv.line([(x - 8, y - 14), (x + 8, y + 14)], (22, 100, 104), 7)
    cv.circle(a[0], a[1], 17, fill=(44, 150, 152), outline=(20, 88, 92), width=6)


def crumbs(cv, pts):
    for x, y, r in pts:
        cv.circle(x, y, r, fill=(222, 160, 84), outline=INK_SOFT, width=3)
        cv.circle(x - r * 0.3, y - r * 0.3, r * 0.35, fill=(250, 205, 130))


def skid_marks(cv, x, y):
    for i, ln in enumerate((120, 92, 64)):
        cv.line([(x - ln, y + i * 15), (x, y + i * 15)], (150, 96, 52), 7)
    for dx, dy, r in [(-128, -16, 13), (-104, -34, 10), (-82, -10, 8),
                      (-140, 8, 9)]:
        cv.circle(x + dx, y + dy, r, fill=(236, 204, 158),
                  outline=INK_SOFT, width=3)


def nest(cv, cx, cy):
    """Little pet bed, whole in frame: domed backrest, pillow, cushion
    pad with a paw print, striped blanket over the front rim."""
    cv.ellipse((cx - 96, cy - 112, cx + 96, cy + 44), fill=(206, 102, 96),
               outline=INK, width=7)
    cv.ellipse((cx - 74, cy - 92, cx + 74, cy + 30), fill=(236, 146, 128),
               outline=INK_SOFT, width=5)
    cv.rrect((cx - 2, cy - 92, cx + 90, cy - 28), 26, fill=(255, 242, 218),
             outline=INK, width=6)
    cv.rrect((cx + 14, cy - 78, cx + 76, cy - 42), 18,
             outline=(232, 200, 160), width=5)
    cv.ellipse((cx - 104, cy - 20, cx + 104, cy + 74), fill=(196, 84, 84),
               outline=INK, width=7)
    cv.ellipse((cx - 84, cy - 34, cx + 84, cy + 40), fill=(250, 222, 188),
               outline=INK_SOFT, width=5)
    # paw print stamped on the sleeping pad
    cv.ellipse((cx - 52, cy - 2, cx - 18, cy + 26), fill=(216, 154, 112))
    for px, py in [(-58, -16), (-42, -24), (-24, -24), (-10, -14)]:
        cv.circle(cx + px, cy + py, 8, fill=(216, 154, 112))
    for i, col in enumerate([(140, 190, 170), (250, 190, 90)]):
        cv.arc((cx - 96 + i * 10, cy + 6 + i * 24, cx + 96 - i * 10,
                cy + 78 + i * 6), 24, 156, col, 13)


# ---------------------------------------------------------------- scene
def scene_flat():
    """Haul rightward across the counter toward a little pet bed."""
    cv = Canvas(N)
    cv.rect((0, 0, W, H), (255, 240, 214))
    kitchen(cv, counter_y=700)
    # counter-top plane the subjects actually stand on, then the front face
    cv.rect((0, 700, W, 792), (226, 176, 116))
    for gy in (726, 752, 778):
        cv.line([(0, gy), (W, gy)], (204, 152, 92), 4)
    cv.rect((0, 792, W, H), (196, 138, 82))
    cv.line([(0, 792), (W, 792)], INK_SOFT, 6)
    for dx0 in (36, 372, 708):
        cv.rrect((dx0, 822, dx0 + 280, H - 26), 18, fill=(188, 130, 78),
                 outline=INK_SOFT, width=5)
        cv.rrect((dx0 + 24, 846, dx0 + 256, H - 50), 14,
                 outline=(164, 110, 62), width=4)
        cv.circle(dx0 + 140, 858, 10, fill=(120, 76, 40), outline=INK, width=4)
    nest(cv, 922, 704)
    shadow(cv, 272, 784, 262, 24, alpha=115)                # contact shadows
    shadow(cv, 724, 790, 195, 26, alpha=90)
    shadow(cv, 922, 782, 108, 19, alpha=85)
    for i, ln in enumerate((330, 262, 190)):                # drag scrapes
        cv.line([(62, 786 + i * 9), (62 + ln, 786 + i * 9)], (160, 108, 60), 6)
    for dx, dy, r in [(512, 748, 15), (540, 734, 11), (562, 752, 9)]:
        cv.circle(dx, dy, r, fill=(242, 216, 174), outline=INK_SOFT, width=3)
    anchor, wraps = croissant(cv, 272, 778, width=492)
    # crumbs scattered in front, all along the drag path
    crumbs(cv, [(52, 786, 9), (108, 790, 7), (162, 784, 10), (226, 789, 8),
                (288, 785, 9), (350, 790, 7), (408, 784, 10), (458, 789, 8),
                (506, 785, 9), (544, 790, 7), (570, 778, 8)])
    skid_marks(cv, 626, 790)                                # slipping feet + dust
    rope(cv, [anchor, (580, 652), (570, 600)], wraps)
    hamster(cv, 724, 614, s=1.08, lean=-16)                 # leaning away, hauling
    for px, py in [(570, 600), (580, 652)]:                 # paws gripping rope
        cv.circle(px, py, 23, fill=(255, 240, 214), outline=INK, width=6)
        for fy in (-10, 1, 12):
            cv.line([(px - 15, py + fy), (px + 9, py + fy - 6)], INK_SOFT, 4)
    return cv


# ---------------------------------------------------------------- output
def downsample(cv):
    """Box-average the 2x render down to 1024x1024 RGB rows."""
    buf, n = cv.buf, cv.n
    rows = []
    for y in range(H):
        r0 = (2 * y) * n * 3
        r1 = r0 + n * 3
        out = bytearray(W * 3)
        for x in range(W):
            i = r0 + 6 * x
            j = r1 + 6 * x
            o = 3 * x
            out[o] = (buf[i] + buf[i + 3] + buf[j] + buf[j + 3] + 2) >> 2
            out[o + 1] = (buf[i + 1] + buf[i + 4] + buf[j + 1] + buf[j + 4] + 2) >> 2
            out[o + 2] = (buf[i + 2] + buf[i + 5] + buf[j + 2] + buf[j + 5] + 2) >> 2
        rows.append(bytes(out))
    return rows


def write_png(path, rows, width, height):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + row for row in rows)
    png = (b"\x89PNG\r\n\x1a\n" +
           chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(raw, 9)) +
           chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def main():
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or os.getcwd()
    rows = downsample(scene_flat())
    write_png(os.path.join(out_dir, "entry.png"), rows, W, H)


if __name__ == "__main__":
    main()
