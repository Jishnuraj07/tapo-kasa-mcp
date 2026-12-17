"""Builders for light-strip effect payloads.

The shapes come from reverse engineering the Tapo app and capturing real
payloads from an L920 strip (see the tapo-l920-reverse-engineering repo):

- sequence effects (`set_lighting_effect`, type "sequence"): verified on device,
  identical to python-kasa's built-in "Aurora" body.
- random effects (`set_lighting_effect`, type "random"): same fields as the
  captured "Christmas" body; how the ranges combine is inferred.
- static effects (`set_lighting_effect`, type "static"): still color bands along
  the strip, one band per color. The type comes from the app's effect-type enum
  (RANDOM, SEQUENCE, STATIC, PULSE). Checked by eye on an L920: the strip ignores
  a static body without the sequence fields, and shows bands with them.

Segment effects (`apply_segment_effect_rule`, e.g. the built-in "star") are
animated presets from the app, not static colors; see lights.py.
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


def static_effect(palette: list[list[int]], *, brightness: int = 100, name: str = "Agent bands") -> dict:
    """Still colored bands along the strip, in the order given (verified on an L920)."""
    _check("brightness", brightness, 1, 100)
    return {
        "custom": 1,
        "id": effect_id(),
        "brightness": brightness,
        "name": name[:32],
        "enable": 1,
        "segments": [0],
        "expansion_strategy": 1,
        "display_colors": palette,
        "type": "static",
        # Without these sequence fields the strip replies OK but keeps its old effect.
        "sequence": palette,
        "transition": 0,
        "duration": 0,
        "direction": 1,
        "spread": 1,
        "repeat_times": 0,
    }
