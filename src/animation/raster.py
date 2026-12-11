"""Minimal RGBA raster canvas + PNG encoder (stdlib only, $0).

The Animation Department's no-cost asset path needs real image files with no
Pillow/network dependency. This module draws flat vector-ish graphics
(gradients, rectangles, lines, circles, stick figures) into a bytearray and
encodes a valid PNG with ``zlib`` + ``struct`` — deterministic for a given
seed, so a storyboard rebuild reproduces byte-identical assets.
"""

from __future__ import annotations

import struct
import zlib


def _blend(dst: bytearray, offset: int, color: tuple) -> None:
    r, g, b, a = color
    if a >= 255:
        dst[offset] = r
        dst[offset + 1] = g
        dst[offset + 2] = b
        dst[offset + 3] = 255
        return
    if a <= 0:
        return
    inv = 255 - a
    dst[offset] = (r * a + dst[offset] * inv) // 255
    dst[offset + 1] = (g * a + dst[offset + 1] * inv) // 255
    dst[offset + 2] = (b * a + dst[offset + 2] * inv) // 255
    dst[offset + 3] = 255


class Canvas:
    """A width x height RGBA canvas with the handful of primitives we need."""

    def __init__(self, width: int, height: int, background: tuple = (0, 0, 0, 255)):
        if width <= 0 or height <= 0:
            raise ValueError("canvas dimensions must be positive")
        self.width = int(width)
        self.height = int(height)
        self.pixels = bytearray(background * (self.width * self.height))

    # ------------------------------------------------------------- pixels
    def set(self, x: int, y: int, color: tuple) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            _blend(self.pixels, (y * self.width + x) * 4, color)

    def fill(self, color: tuple) -> None:
        self.pixels[:] = bytearray(color * (self.width * self.height))

    def fill_rect(self, x0: int, y0: int, x1: int, y1: int, color: tuple) -> None:
        x0, x1 = sorted((int(x0), int(x1)))
        y0, y1 = sorted((int(y0), int(y1)))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(self.width, x1), min(self.height, y1)
        row = bytearray(color * max(0, x1 - x0))
        for y in range(y0, y1):
            start = (y * self.width + x0) * 4
            self.pixels[start:start + len(row)] = row

    def gradient_v(self, top: tuple, bottom: tuple) -> None:
        """Vertical two-stop gradient across the whole canvas."""
        for y in range(self.height):
            t = y / max(1, self.height - 1)
            color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(4))
            row = bytes(color) * self.width
            start = y * self.width * 4
            self.pixels[start:start + len(row)] = row

    def line(self, x0: int, y0: int, x1: int, y1: int, color: tuple,
             thickness: int = 1) -> None:
        """Bresenham line with square brush of the given thickness."""
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        radius = max(0, thickness // 2)
        while True:
            if radius:
                self.fill_rect(x0 - radius, y0 - radius,
                               x0 + radius + 1, y0 + radius + 1, color)
            else:
                self.set(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def circle(self, cx: int, cy: int, radius: int, color: tuple,
               *, filled: bool = False, thickness: int = 2) -> None:
        cx, cy, r = int(cx), int(cy), int(radius)
        if r <= 0:
            return
        if filled:
            rr = r * r
            for y in range(cy - r, cy + r + 1):
                span = int((rr - (y - cy) ** 2) ** 0.5)
                if span >= 0:
                    self.fill_rect(cx - span, y, cx + span + 1, y + 1, color)
            return
        # Midpoint circle outline.
        x, y = r, 0
        err = 1 - r
        while x >= y:
            for px, py in ((x, y), (y, x), (-x, y), (-y, x),
                           (x, -y), (y, -x), (-x, -y), (-y, -x)):
                self._thick_point(cx + px, cy + py, color, thickness)
            y += 1
            if err < 0:
                err += 2 * y + 1
            else:
                x -= 1
                err += 2 * (y - x) + 1

    def _thick_point(self, x: int, y: int, color: tuple, thickness: int) -> None:
        radius = max(0, thickness // 2)
        if radius:
            self.fill_rect(x - radius, y - radius,
                           x + radius + 1, y + radius + 1, color)
        else:
            self.set(x, y, color)

    # ---------------------------------------------------------------- PNG
    def png_bytes(self) -> bytes:
        """Encode as an 8-bit RGBA PNG (valid, decodable, deterministic)."""
        def chunk(tag: bytes, payload: bytes) -> bytes:
            return (struct.pack(">I", len(payload)) + tag + payload
                    + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

        raw = bytearray()
        stride = self.width * 4
        for y in range(self.height):
            raw.append(0)  # filter type 0 (None) per scanline
            start = y * stride
            raw += self.pixels[start:start + stride]
        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 6, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
                + chunk(b"IEND", b""))

    def save(self, path: str) -> str:
        data = self.png_bytes()
        with open(path, "wb") as fh:
            fh.write(data)
        return path
