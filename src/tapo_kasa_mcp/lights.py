"""Reading and restoring light state; shared by the light tools and scenes.

Tapo light strips have two kinds of pattern on top of a plain color: lighting
effects (`set_lighting_effect`: built-in, custom, and the static bands from
`segment_colors`) and the app's segment effects (`apply_segment_effect_rule`,
animated presets such as "star", which twinkles).
Observed on an L920 (firmware 1.4.4):
- the device info carries the segment effect as `segment_effect`;
- applying a segment effect turns the strip on and stops a lighting effect;
- setting a color, starting a lighting effect, or changing brightness switches a
  segment effect off; power off/on keeps it;
- a segment effect sent with `enable: 0` is only switched off: its colors and
  brightness in that request are ignored.
"""

from __future__ import annotations

from typing import Any

from kasa import Device, Module
from kasa.smart import SmartDevice


def _has(light: Any, attribute: str) -> bool:
    try:
        return bool(light.has_feature(attribute))
    except Exception:  # noqa: BLE001
        return False


# ---------- segment effects (Tapo light strips) ----------


def segment_rule_now(dev: Device) -> dict[str, Any] | None:
    try:
        rule = (getattr(dev, "sys_info", None) or {}).get("segment_effect")
    except Exception:  # noqa: BLE001
        return None
    return rule if isinstance(rule, dict) else None


def active_segment_effect(dev: Device) -> dict[str, Any] | None:
    """The app segment effect running right now (e.g. "star"), or None."""
    rule = segment_rule_now(dev)
    return rule if rule and rule.get("enable") else None


async def apply_segment_effect(dev: Device, rule: dict[str, Any]) -> None:
    """Re-send a segment effect exactly as the device reported it (used by scenes)."""
    await dev._query_helper("apply_segment_effect_rule", {**rule, "enable": 1})


async def stop_segments(dev: Device) -> bool:
    rule = active_segment_effect(dev)
    if not rule:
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
        effect_info = (getattr(dev, "sys_info", None) or {}).get("lighting_effect") or {}
        if effect_running(dev) and isinstance(effect_info.get("brightness"), int):
            out["brightness"] = effect_info["brightness"]  # what the strip shows while the effect runs
    segment_effect = active_segment_effect(dev)
    if segment_effect:
        out["segment_effect"] = segment_effect.get("name") or "on"  # replaces the plain color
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
        "segment_colors": Module.LightEffect in dev.modules
        and bool(getattr(dev.modules[Module.LightEffect], "has_custom_effects", False)),
    }
    if caps["white_temperature"] and Module.ColorTemperature in dev.modules:
        lo, hi = dev.modules[Module.ColorTemperature].valid_temperature_range
        caps["kelvin_range"] = [lo, hi]
    return caps


# ---------- changes ----------


async def stop_patterns(dev: Device) -> list[str]:
    """Stop a running lighting effect (including bands) and any segment effect."""
    stopped = []
    if Module.LightEffect in dev.modules:
        eff = dev.modules[Module.LightEffect]
        running = eff.effect
        if running != eff.LIGHT_EFFECTS_OFF:
            await eff.set_effect(eff.LIGHT_EFFECTS_OFF)
            stopped.append(running)
    if await stop_segments(dev):
        stopped.append("segment effect")
    return stopped


async def apply_light(
    dev: Device,
    *,
    brightness: int | None = None,
    hsb: tuple[int, int, int] | None = None,
    kelvin: int | None = None,
) -> None:
    """Turn the light on and set color / white temperature / brightness.

    A brightness-only change keeps a running lighting effect and dims it. On an L920
    a plain brightness change drops the effect, and python-kasa's own effect dimming
    (`bAdjusted: true`) dropped our static bands; `bAdjusted: 1` keeps them (verified).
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
        if effect_running(dev) and is_tapo(dev):
            await dev._query_helper("set_lighting_effect", {"brightness": brightness, "bAdjusted": 1})
        else:
            await light.set_brightness(brightness)


def is_tapo(dev: Device) -> bool:
    """Tapo (smart-protocol) device; Kasa IOT devices take different raw requests."""
    return isinstance(dev, SmartDevice) or bool(getattr(dev, "is_tapo_fake", False))


def effect_running(dev: Device) -> bool:
    if Module.LightEffect not in dev.modules:
        return False
    eff = dev.modules[Module.LightEffect]
    return eff.effect != eff.LIGHT_EFFECTS_OFF
