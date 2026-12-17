"""Scenes: named snapshots of devices' power and light state, restorable later.

Stored in ~/.tapo-kasa-mcp/scenes.json. A scene captures on/off, brightness,
color or white temperature, a running built-in effect, and a light strip's app
segment effect (e.g. "star"). A custom effect, including segment_colors bands,
cannot be read back from the device, so it is restored as the plain color.
"""

from __future__ import annotations

from typing import Any

from kasa import Device, Module

from .lights import active_segment_effect, apply_light, apply_segment_effect, light_state, stop_patterns, stop_segments
from .storage import load_json, save_json

SCENES_FILE = "scenes.json"


def load_scenes() -> dict[str, Any]:
    data = load_json(SCENES_FILE, {})
    return data if isinstance(data, dict) else {}


def save_scenes(scenes: dict[str, Any]) -> None:
    save_json(SCENES_FILE, scenes)


def snapshot(dev: Device) -> dict[str, Any]:
    state: dict[str, Any] = {"on": bool(dev.is_on)}
    light = light_state(dev)
    if light:
        light.pop("segment_effect", None)
        rule = active_segment_effect(dev)
        if rule:
            light["segment_rule"] = rule  # stored whole, re-sent as-is
        state["light"] = light
    return state


async def restore(dev: Device, state: dict[str, Any]) -> None:
    light = state.get("light") or {}
    rule = light.get("segment_rule")
    if not state.get("on"):
        # Leave the strip's segment effect as it was, so it comes back (or doesn't)
        # the next time it is switched on. Applying it turns the strip on.
        if rule:
            await apply_segment_effect(dev, rule)
        elif active_segment_effect(dev):
            await stop_segments(dev)
        await dev.turn_off()
        return
    if not dev.is_on:
        await dev.turn_on()
    if not light or Module.Light not in dev.modules:
        return
    if rule:
        await apply_segment_effect(dev, rule)
        return
    effect = light.get("effect")
    if effect and Module.LightEffect in dev.modules:
        eff = dev.modules[Module.LightEffect]
        if effect in eff.effect_list and effect != eff.LIGHT_EFFECTS_OFF:
            await eff.set_effect(effect, brightness=light.get("brightness"))  # also ends a segment effect
            return
    await stop_patterns(dev)
    if light.get("kelvin"):
        await apply_light(dev, brightness=light.get("brightness"), kelvin=light["kelvin"])
    elif light.get("hsb"):
        h, s, v = light["hsb"]
        await apply_light(dev, brightness=light.get("brightness") or v, hsb=(h, s, v))
    elif light.get("brightness"):
        await apply_light(dev, brightness=light["brightness"])
