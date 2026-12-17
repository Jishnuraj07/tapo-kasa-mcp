"""Builders for light-strip effect payloads.

The shapes come from reverse engineering the Tapo app and capturing real
payloads from an L920 strip (see the tapo-l920-reverse-engineering repo):

- sequence effects (`set_lighting_effect`, type "sequence"): verified on device,
  identical to python-kasa's built-in "Aurora" body.
- random effects (`set_lighting_effect`, type "random"): same fields as the
  captured "Christmas" body; how the ranges combine is inferred.
- segment effects (`apply_segment_effect_rule`): the L920 rejects rules with a
  new id (PARAMS_ERROR), but accepts its built-in "star" preset with any colors
  and reports them back unchanged. Tapo light strips only.
"""

from __future__ import annotations

import random
import secrets
import string


def effect_id() -> str:
    alphabet = string.ascii_letters + string.digits
    return "TapoStrip_" + "".join(secrets.choice(alphabet) for _ in range(22))


def _check(name: str, value: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"{name} must be an integer {lo}-{hi}, got {value!r}")
    return value


def sequence_effect(
    palette: list[list[int]],
    *,
    brightness: int = 100,
    transition_ms: int = 1500,
    direction: int = 4,
    spread: int = 7,
    name: str = "Agent effect",
) -> dict:
    """Colors flow along the strip in order, cross-fading every `transition_ms`."""
    _check("brightness", brightness, 1, 100)
    _check("transition_ms", transition_ms, 0, 60000)
    _check("direction", direction, 1, 4)
    _check("spread", spread, 1, 16)
    return {
        "custom": 1,
        "id": effect_id(),
        "brightness": brightness,
        "name": name[:32],
        "enable": 1,
        "segments": [0],
        "expansion_strategy": 1,
        "display_colors": palette,
        "type": "sequence",
        "duration": 0,
        "transition": transition_ms,
        "direction": direction,
        "spread": spread,
        "repeat_times": 0,
        "sequence": palette,
    }


def random_effect(
    palette: list[list[int]],
    *,
    brightness: int = 100,
    duration_ms: int = 5000,
    fadeoff_ms: int = 2000,
    name: str = "Agent twinkle",
) -> dict:
    """Twinkling: random LEDs light up in the palette colors and fade out."""
    _check("brightness", brightness, 1, 100)
    _check("duration_ms", duration_ms, 100, 60000)
    _check("fadeoff_ms", fadeoff_ms, 0, 60000)
    h0, s0, _ = palette[0]
    return {
        "custom": 1,
        "id": effect_id(),
        "brightness": brightness,
        "name": name[:32],
        "enable": 1,
        "segments": [0],
        "expansion_strategy": 1,
        "display_colors": palette,
        "type": "random",
        "hue_range": [h0, min(h0 + 10, 360)],
        "saturation_range": [max(0, s0 - 10), s0],
        "brightness_range": [50, 100],
        "duration": duration_ms,
        "transition": 0,
        "init_states": [[h0, 0, 100]],
        "fadeoff": fadeoff_ms,
        "random_seed": random.randint(1, 100),
        "backgrounds": [[h, s, max(1, round(b * 0.75))] for h, s, b in palette],
    }


# TP-Link's global id for the built-in "star" segment preset (the same on every strip).
STAR_SEGMENT_PRESET = "TapoStrip_3yT4igiBxSouTdlEOi3XpK"


def segment_rule(palette: list[list[int]], *, brightness: int = 100) -> dict:
    """Static colors laid out along the strip's segments (Tapo light strips)."""
    _check("brightness", brightness, 1, 100)
    return {
        "id": STAR_SEGMENT_PRESET,
        "name": "star",
        "custom": 0,
        "enable": 1,
        "brightness": brightness,
        # The 4th value is 0 in every rule we captured. It is not a segment index;
        # most likely a color-temperature slot, where 0 means "use hue/saturation".
        "display_colors": [[h, s, b, 0] for h, s, b in palette],
    }
