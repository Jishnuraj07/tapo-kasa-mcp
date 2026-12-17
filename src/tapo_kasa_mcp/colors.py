"""Turn the color words agents use into HSB or a white color temperature.

Accepted forms (case-insensitive):
- names: "red", "orange", "amber", "teal", ... (see NAMED_HSB)
- white tones: "warm white", "daylight", "cool white" (see NAMED_KELVIN)
- kelvin: "2700K" / "2700k"
- hex: "#ff8800", "ff8800", "#f80"
- explicit HSB: [hue 0-360, saturation 0-100, brightness 1-100] or "hsb(30, 100, 80)"
"""

from __future__ import annotations

import colorsys
import re
from dataclasses import dataclass

NAMED_HSB: dict[str, tuple[int, int, int]] = {
    "red": (0, 100, 100),
    "crimson": (348, 91, 86),
    "orange": (30, 100, 100),
    "amber": (40, 100, 100),
    "gold": (48, 100, 100),
    "yellow": (58, 100, 100),
    "lime": (90, 100, 100),
    "green": (120, 100, 100),
    "mint": (150, 60, 100),
    "teal": (175, 100, 75),
    "cyan": (180, 100, 100),
    "aqua": (185, 80, 100),
    "sky": (200, 70, 100),
    "blue": (240, 100, 100),
    "royal blue": (225, 85, 90),
    "indigo": (265, 100, 90),
    "purple": (280, 100, 100),
    "violet": (285, 65, 100),
    "lavender": (270, 35, 100),
    "magenta": (300, 100, 100),
    "pink": (330, 55, 100),
    "hot pink": (330, 80, 100),
    "rose": (345, 75, 100),
    "white": (0, 0, 100),
}

NAMED_KELVIN: dict[str, int] = {
    "candle": 2500,
    "warm white": 2700,
    "warm": 2700,
    "soft white": 3000,
    "neutral white": 4000,
    "neutral": 4000,
    "daylight": 5500,
    "cool white": 6500,
    "cool": 6500,
}

_HEX = re.compile(r"^#?([0-9a-f]{3}|[0-9a-f]{6})$")
_KELVIN = re.compile(r"^(\d{4,5})\s*k$")
_HSB = re.compile(r"^hsb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$")


@dataclass(frozen=True)
class ColorSpec:
    hsb: tuple[int, int, int] | None = None
    kelvin: int | None = None


def check_hsb(h: int, s: int, b: int) -> tuple[int, int, int]:
    for name, value, lo, hi in (("hue", h, 0, 360), ("saturation", s, 0, 100), ("brightness", b, 1, 100)):
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise ValueError(f"{name} must be an integer {lo}-{hi}, got {value!r}")
    return h, s, b


def hex_to_hsb(value: str) -> tuple[int, int, int]:
    digits = value.lstrip("#")
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    r, g, b = (int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return round(h * 360) % 360, round(s * 100), max(1, round(v * 100))


def parse_color(value: object) -> ColorSpec:
    if isinstance(value, (list, tuple)):
        if len(value) != 3:
            raise ValueError(f"an HSB color needs 3 numbers [hue, saturation, brightness], got {value!r}")
        return ColorSpec(hsb=check_hsb(*value))
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"unsupported color {value!r}")
    text = " ".join(value.strip().lower().split())
    if text in NAMED_HSB:
        return ColorSpec(hsb=NAMED_HSB[text])
    if text in NAMED_KELVIN:
        return ColorSpec(kelvin=NAMED_KELVIN[text])
    if m := _KELVIN.match(text):
        return ColorSpec(kelvin=int(m.group(1)))
    if _HEX.match(text):
        return ColorSpec(hsb=hex_to_hsb(text))
    if m := _HSB.match(text):
        return ColorSpec(hsb=check_hsb(*(int(g) for g in m.groups())))
    raise ValueError(
        f"unknown color {value!r}. Use a name ({', '.join(sorted(NAMED_HSB))}), "
        "a white tone (warm white, daylight, cool white), '2700K', '#rrggbb', or [h, s, b]."
    )


def parse_palette(colors: list[object]) -> list[list[int]]:
    """Colors for effects: HSB only (white tones map to plain white)."""
    if not isinstance(colors, list) or not 1 <= len(colors) <= 16:
        raise ValueError("colors must be a list of 1-16 colors")
    palette = []
    for c in colors:
        spec = parse_color(c)
        palette.append(list(spec.hsb) if spec.hsb else [0, 0, 100])
    return palette
