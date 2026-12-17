"""Reading and restoring light state; shared by the light tools and scenes."""

from __future__ import annotations

from typing import Any

from kasa import Device, Module


def _has(light: Any, attribute: str) -> bool:
    try:
        return bool(light.has_feature(attribute))
    except Exception:  # noqa: BLE001
        return False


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
    }
    if caps["white_temperature"] and Module.ColorTemperature in dev.modules:
        lo, hi = dev.modules[Module.ColorTemperature].valid_temperature_range
        caps["kelvin_range"] = [lo, hi]
    return caps


async def stop_effect(dev: Device) -> None:
    if Module.LightEffect in dev.modules:
        eff = dev.modules[Module.LightEffect]
        if eff.effect != eff.LIGHT_EFFECTS_OFF:
            await eff.set_effect(eff.LIGHT_EFFECTS_OFF)


async def apply_light(
    dev: Device,
    *,
    brightness: int | None = None,
    hsb: tuple[int, int, int] | None = None,
    kelvin: int | None = None,
) -> None:
    """Turn the light on and set color / white temperature / brightness."""
    light = dev.modules[Module.Light]
    if not dev.is_on:
        await dev.turn_on()
    if hsb is not None:
        if not _has(light, "hsv"):
            raise ValueError(f"{dev.alias} can't show colors (white only).")
        await stop_effect(dev)
        h, s, v = hsb
        await light.set_hsv(h, s, brightness if brightness is not None else v)
    elif kelvin is not None:
        if not _has(light, "color_temp"):
            raise ValueError(f"{dev.alias} has no adjustable white temperature.")
        lo, hi = dev.modules[Module.ColorTemperature].valid_temperature_range
        if not lo <= kelvin <= hi:
            raise ValueError(f"{dev.alias} supports {lo}-{hi} K, got {kelvin} K")
        await stop_effect(dev)
        await light.set_color_temp(kelvin, brightness=brightness)
    elif brightness is not None:
        if not _has(light, "brightness"):
            raise ValueError(f"{dev.alias} isn't dimmable.")
        await light.set_brightness(brightness)
