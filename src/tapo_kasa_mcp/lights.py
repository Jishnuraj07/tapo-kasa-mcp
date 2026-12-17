"""Reading and restoring light state; shared by the light tools and scenes.

Tapo light strips have two kinds of pattern on top of a plain color: animated
effects (`set_lighting_effect`) and segment colors (`apply_segment_effect_rule`).
Observed on an L920 (firmware 1.4.4):
- the device info carries the segment rule as `segment_effect`;
- applying segment colors turns the strip on and stops a running effect;
- setting a color, starting an effect, or changing brightness switches segment
  colors off; power off/on keeps them;
- a rule sent with `enable: 0` is only switched off: its colors and brightness
  in that request are ignored.
"""

from __future__ import annotations

from typing import Any

from kasa import Device, Module

from .effects import segment_rule


def _has(light: Any, attribute: str) -> bool:
    try:
        return bool(light.has_feature(attribute))
    except Exception:  # noqa: BLE001
        return False


# ---------- segment colors (Tapo light strips) ----------


def segment_rule_now(dev: Device) -> dict[str, Any] | None:
    try:
        rule = (getattr(dev, "sys_info", None) or {}).get("segment_effect")
    except Exception:  # noqa: BLE001
        return None
    return rule if isinstance(rule, dict) else None


def active_segments(dev: Device) -> dict[str, Any] | None:
    """The segment colors showing right now, or None."""
    rule = segment_rule_now(dev)
    if not rule or not rule.get("enable"):
        return None
    return {
        "colors": [list(c[:3]) for c in rule.get("display_colors", [])],
        "brightness": rule.get("brightness"),
    }


async def apply_segments(dev: Device, palette: list[list[int]], brightness: int) -> dict[str, Any]:
    rule = segment_rule(palette, brightness=max(1, min(100, int(brightness))))
    await dev._query_helper("apply_segment_effect_rule", rule)
    return rule


async def stop_segments(dev: Device) -> bool:
    rule = segment_rule_now(dev)
    if not rule or not rule.get("enable"):
        return False
    await dev._query_helper("apply_segment_effect_rule", {**rule, "enable": 0})
    return True


# ---------- state ----------


def light_state(dev: Device) -> dict[str, Any] | None:
    if Module.Light not in dev.modules:
        return None
    light = dev.modules[Module.Light]
    out: dict[str, Any] = {}
    if _has(light, "brightness"):
        out["brightness"] = light.brightness
    if _has(light, "hsv"):
        h, s, v = light.hsv
        out["hsb"] = [h, s, v]
    if _has(light, "color_temp") and light.color_temp:
        out["kelvin"] = light.color_temp
    if Module.LightEffect in dev.modules:
        out["effect"] = dev.modules[Module.LightEffect].effect
    segments = active_segments(dev)
    if segments:
        out["segments"] = segments  # shown instead of the plain color while on
    return out


def capabilities(dev: Device) -> dict[str, Any]:
    if Module.Light not in dev.modules:
        return {}
    light = dev.modules[Module.Light]
    caps: dict[str, Any] = {
        "dimmable": _has(light, "brightness"),
        "color": _has(light, "hsv"),
        "white_temperature": _has(light, "color_temp"),
        "effects": Module.LightEffect in dev.modules,
        "segment_colors": segment_rule_now(dev) is not None,
    }
    if caps["white_temperature"] and Module.ColorTemperature in dev.modules:
        lo, hi = dev.modules[Module.ColorTemperature].valid_temperature_range
        caps["kelvin_range"] = [lo, hi]
    return caps


# ---------- changes ----------


async def stop_patterns(dev: Device) -> list[str]:
    """Stop a running effect and switch segment colors off. Returns what was stopped."""
    stopped = []
    if Module.LightEffect in dev.modules:
        eff = dev.modules[Module.LightEffect]
        if eff.effect != eff.LIGHT_EFFECTS_OFF:
            await eff.set_effect(eff.LIGHT_EFFECTS_OFF)
            stopped.append("effect")
    if await stop_segments(dev):
        stopped.append("segments")
    return stopped


async def apply_light(
    dev: Device,
    *,
    brightness: int | None = None,
    hsb: tuple[int, int, int] | None = None,
    kelvin: int | None = None,
) -> None:
    """Turn the light on and set color / white temperature / brightness.

    A brightness-only change keeps segment colors (re-sent at the new brightness),
    because the strip would otherwise drop them.
    """
    light = dev.modules[Module.Light]
    if not dev.is_on:
        await dev.turn_on()
    if hsb is not None:
        if not _has(light, "hsv"):
            raise ValueError(f"{dev.alias} can't show colors (white only).")
        await stop_patterns(dev)
        h, s, v = hsb
        await light.set_hsv(h, s, brightness if brightness is not None else v)
    elif kelvin is not None:
        if not _has(light, "color_temp"):
            raise ValueError(f"{dev.alias} has no adjustable white temperature.")
        lo, hi = dev.modules[Module.ColorTemperature].valid_temperature_range
        if not lo <= kelvin <= hi:
            raise ValueError(f"{dev.alias} supports {lo}-{hi} K, got {kelvin} K")
        await stop_patterns(dev)
        await light.set_color_temp(kelvin, brightness=brightness)
    elif brightness is not None:
        if not _has(light, "brightness"):
            raise ValueError(f"{dev.alias} isn't dimmable.")
        segments = active_segments(dev)
        if segments:
            await apply_segments(dev, segments["colors"], brightness)
        else:
            await light.set_brightness(brightness)
