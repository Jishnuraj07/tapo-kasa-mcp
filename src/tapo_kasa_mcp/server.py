"""The MCP server: tools that let agents control TP-Link Kasa / Tapo devices."""

from __future__ import annotations

import asyncio
import functools
from dataclasses import dataclass
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from kasa import Device, KasaException, Module
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import effects, music
from .colors import parse_color, parse_palette
from .features import coerce, describe, jsonable, visible
from .lights import apply_light, capabilities, light_state, stop_patterns
from .credentials import SetupError
from .registry import Registry, Target
from .scenes import load_scenes, restore, save_scenes, snapshot

INSTRUCTIONS = """\
Controls TP-Link Kasa and Tapo smart devices (plugs, power strips, bulbs, light
strips, switches, hub sensors) on the local network.

- Call list_devices first; refer to devices by their app name (case-insensitive,
  a unique part of the name works), by IP, or use the groups "all", "lights", "plugs".
- Colors accept names ("teal", "warm white"), "#rrggbb", "2700K", or [hue 0-360,
  saturation 0-100, brightness 1-100].
- set_light turns a light on and sets brightness / color / white temperature in one call.
- Light strips also support built-in effects (list_effects / set_effect), custom
  animated effects (custom_effect) and still colored bands along the strip (segment_colors).
  set_effect(device, "off") clears any effect or bands; a new color clears them too.
- music_sync makes a light strip pulse to whatever this PC is playing (Spotify, YouTube,
  games): it listens to the speaker output, not a microphone. It runs until
  stop_music_sync or any other change to that light, then puts the light back.
- Scenes save and restore the state of several devices at once.
"""

server = MCPServer("tapo-kasa", instructions=INSTRUCTIONS)
registry = Registry()

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


F = TypeVar("F", bound=Callable[..., Awaitable[Any]])


def tool(annotations: ToolAnnotations) -> Callable[[F], F]:
    """Register a tool whose expected failures reach the agent as readable messages."""

    def decorate(fn: F) -> F:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except (ValueError, SetupError) as e:
                raise ToolError(str(e)) from e
            except (KasaException, TimeoutError, OSError) as e:
                raise ToolError(f"The device didn't respond as expected ({type(e).__name__}: {e}).") from e

        server.tool(annotations=annotations)(wrapper)
        return fn

    return decorate


def _check_int(name: str, value: int | None, lo: int, hi: int) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi):
        raise ValueError(f"{name} must be an integer {lo}-{hi}, got {value!r}")


def summarize(dev: Device, name: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "host": dev.host,
        "model": dev.model,
        "type": dev.device_type.name,
        "on": dev.is_on,
    }
    light = light_state(dev)
    if light is not None:
        out["light"] = light
    running = _music.get(dev.host)
    if running is not None:
        out["music_sync"] = running.sync.status()
    if Module.Energy in dev.modules:
        try:
            out["power_w"] = jsonable(dev.modules[Module.Energy].current_consumption)
        except Exception:  # noqa: BLE001
            pass
    if dev.children:
        out["sockets"] = [{"name": c.alias, "on": c.is_on} for c in dev.children]
    return out


async def _one(name: str) -> Target:
    return await registry.find(name)


async def _state(target: Target, timeout: float = 10) -> dict[str, Any]:
    label = registry.label(target)
    try:
        return await asyncio.wait_for(registry.run(target, lambda d: _async(summarize(d, label))), timeout)
    except Exception as e:  # noqa: BLE001 - report per device, don't fail the whole list
        return {"name": label, "host": target[0].host, "error": f"{type(e).__name__}: {e}"}


async def _async(value: Any) -> Any:
    return value


# ---------------- discovery & info ----------------


@tool(READ)
async def list_devices(refresh: bool = False, with_state: bool = True) -> dict[str, Any]:
    """List known devices. refresh=true rescans the network (takes ~15 s).

    with_state=true also reads each device's current on/off and light state.
    """
    if refresh or not registry.records:
        await registry.discover()
    targets: list[Target] = [(r, None) for r in registry.records]
    if with_state:
        devices = await asyncio.gather(*(_state(t) for t in targets))
    else:
        devices = [
            {
                "name": r.alias,
                "host": r.host,
                "model": r.model,
                "type": r.device_type,
                **({"sockets": [c.alias for c in r.children]} if r.children else {}),
            }
            for r, _ in targets
        ]
    result: dict[str, Any] = {"devices": list(devices)}
    if registry.unreachable:
        result["unreachable"] = registry.unreachable
    return result


@tool(READ)
async def device_status(device: str) -> dict[str, Any]:
    """Full state of one device: power, light state and capabilities, energy, and its features."""
    target = await _one(device)
    label = registry.label(target)

    async def act(dev: Device) -> dict[str, Any]:
        out = summarize(dev, label)
        caps = capabilities(dev)
        if caps:
            out["capabilities"] = caps
        out["features"] = [describe(f) for f in dev.features.values() if visible(f)]
        return out

    return await registry.run(target, act)


@tool(READ)
async def list_features(device: str, include_debug: bool = False) -> list[dict[str, Any]]:
    """Every feature a device exposes (switches, numbers, choices, sensors), with current values.

    Features marked settable can be changed with set_feature.
    """
    target = await _one(device)
    return await registry.run(
        target, lambda dev: _async([describe(f) for f in dev.features.values() if visible(f, include_debug)])
    )


@tool(WRITE)
async def set_feature(device: str, feature: str, value: str | int | bool) -> dict[str, Any]:
    """Change any settable feature by id (see list_features), e.g. 'led' off, 'auto_off_minutes' 30."""
    target = await _one(device)

    async def act(dev: Device) -> dict[str, Any]:
        feat = dev.features.get(feature)
        if feat is None or not visible(feat, include_debug=True):
            raise ValueError(f"{dev.alias} has no feature '{feature}'. Call list_features to see them.")
        new_value = coerce(feat, value)
        await feat.set_value(new_value)
        await dev.update()
        return describe(dev.features[feature])

    return await registry.run(target, act)


# ---------------- power ----------------


@tool(WRITE)
async def set_power(devices: list[str], on: bool) -> dict[str, Any]:
    """Turn devices on or off. Accepts names, IPs, power-strip sockets, or the groups 'all', 'lights', 'plugs'."""
    targets = await registry.expand(devices)

    async def one(target: Target) -> dict[str, Any]:
        label = registry.label(target)

        async def act(dev: Device) -> dict[str, Any]:
            await (dev.turn_on() if on else dev.turn_off())
            return {"name": label, "on": on}

        try:
            await _end_music(target)
            return await registry.run(target, act)
        except Exception as e:  # noqa: BLE001 - one failure must not hide the others
            return {"name": label, "error": f"{type(e).__name__}: {e}"}

    return {"results": list(await asyncio.gather(*(one(t) for t in targets)))}


# ---------------- lights ----------------


@tool(WRITE)
async def set_light(
    device: str,
    on: bool = True,
    brightness: int | None = None,
    color: str | list[int] | None = None,
    color_temp: int | None = None,
) -> dict[str, Any]:
    """Turn a light on (or off) and set any of brightness (1-100), color, or white temperature in kelvin.

    color: a name ("teal"), white tone ("warm white"), "#ff8800", "2700K", or [hue, saturation, brightness].
    Setting a color or white temperature stops a running effect or bands;
    changing only brightness keeps them and dims them.
    """
    _check_int("brightness", brightness, 1, 100)
    spec = parse_color(color) if color is not None else None
    kelvin = color_temp if color_temp is not None else (spec.kelvin if spec else None)
    hsb = spec.hsb if spec else None
    if hsb is not None and color_temp is not None:
        raise ValueError("give either color or color_temp, not both")
    target = await _one(device)
    label = registry.label(target)
    await _end_music(target)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.Light not in dev.modules:
            raise ValueError(f"{label} is not a light. Use set_power instead.")
        if not on:
            await dev.turn_off()
        else:
            await apply_light(dev, brightness=brightness, hsb=hsb, kelvin=kelvin)
        await dev.update()
        return summarize(dev, label)

    return await registry.run(target, act)


@tool(READ)
async def list_effects(device: str) -> dict[str, Any]:
    """Built-in effects a light strip or bulb supports, and the one running now."""
    target = await _one(device)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.LightEffect not in dev.modules:
            raise ValueError(f"{dev.alias} has no effects.")
        eff = dev.modules[Module.LightEffect]
        return {"current": eff.effect, "effects": [e for e in eff.effect_list if e != eff.LIGHT_EFFECTS_OFF]}

    return await registry.run(target, act)


@tool(WRITE)
async def set_effect(device: str, effect: str, brightness: int | None = None) -> dict[str, Any]:
    """Start a built-in effect by name (see list_effects).

    'off' stops whatever pattern is showing: an effect, a custom effect, bands, or an app
    segment effect.
    The light stays on in its plain color.
    """
    _check_int("brightness", brightness, 1, 100)
    target = await _one(device)
    label = registry.label(target)
    await _end_music(target)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.LightEffect not in dev.modules:
            raise ValueError(f"{label} has no effects.")
        eff = dev.modules[Module.LightEffect]
        wanted = effect.strip().lower()
        if wanted in ("off", "none", "stop"):
            stopped = await stop_patterns(dev)
            await dev.update()
            return {**summarize(dev, label), "stopped": stopped or ["nothing was running"]}
        name = next((e for e in eff.effect_list if e.lower() == wanted), None)
        if name is None:
            raise ValueError(f"Unknown effect '{effect}'. Available: {', '.join(eff.effect_list[1:])}")
        if not dev.is_on:
            await dev.turn_on()
        await eff.set_effect(name, brightness=brightness)  # the strip drops a segment effect itself
        await dev.update()
        return summarize(dev, label)

    return await registry.run(target, act)


@tool(WRITE)
async def custom_effect(
    device: str,
    colors: list[str | list[int]],
    style: str = "flow",
    brightness: int = 100,
    speed_ms: int | None = None,
    direction: int = 4,
    spread: int = 7,
    name: str | None = None,
) -> dict[str, Any]:
    """Play a custom animated effect on a light strip.

    colors: 1-16 colors (names, "#hex" or [h, s, b]).
    style: "flow" - colors travel along the strip, cross-fading every speed_ms (default 1500);
           "twinkle" - random LEDs sparkle in the colors, each lasting about speed_ms (default 5000).
    direction (1-4) and spread (1-16) shape the "flow" style.
    """
    palette = parse_palette(colors)
    style_key = style.strip().lower()
    if style_key == "flow":
        body = effects.sequence_effect(
            palette,
            brightness=brightness,
            transition_ms=1500 if speed_ms is None else speed_ms,
            direction=direction,
            spread=spread,
            name=name or "Agent flow",
        )
    elif style_key == "twinkle":
        body = effects.random_effect(
            palette,
            brightness=brightness,
            duration_ms=5000 if speed_ms is None else speed_ms,
            name=name or "Agent twinkle",
        )
    else:
        raise ValueError("style must be 'flow' or 'twinkle'")
    target = await _one(device)
    label = registry.label(target)
    await _end_music(target)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.LightEffect not in dev.modules or not dev.modules[Module.LightEffect].has_custom_effects:
            raise ValueError(f"{label} doesn't support custom effects.")
        if not dev.is_on:
            await dev.turn_on()
        await dev.modules[Module.LightEffect].set_custom_effect(body)
        _sent_effects[dev.host] = body
        await dev.update()
        return {"device": summarize(dev, label), "sent": body}

    return await registry.run(target, act)


@tool(WRITE)
async def segment_colors(device: str, colors: list[str | list[int]], brightness: int = 100) -> dict[str, Any]:
    """Show still colored bands along a light strip, in the order given (e.g. red, white, blue).

    colors: 1-16 colors (names, "#hex" or [h, s, b]); each becomes one band (verified on an L920).
    Turns the strip on and replaces a running effect. To dim, call set_light with only
    brightness (the bands stay). To clear, call set_effect(device, "off") or set a color.
    """
    _check_int("brightness", brightness, 1, 100)
    body = effects.static_effect(parse_palette(colors), brightness=brightness)
    target = await _one(device)
    label = registry.label(target)
    await _end_music(target)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.LightEffect not in dev.modules or not dev.modules[Module.LightEffect].has_custom_effects:
            raise ValueError(f"{label} doesn't support colored bands (light strips only).")
        if not dev.is_on:
            await dev.turn_on()
        await dev.modules[Module.LightEffect].set_custom_effect(body)
        _sent_effects[dev.host] = body
        await dev.update()
        return {"device": summarize(dev, label), "bands": [c for c in body["display_colors"]]}

    return await registry.run(target, act)


# ---------------- music ----------------


@dataclass
class _MusicRun:
    sync: music.MusicSync
    target: Target
    label: str
    before: dict[str, Any]
    effect: dict[str, Any] | None  # the custom effect / bands showing before, to put back
    refresher: asyncio.Task[None] | None = None


_music: dict[str, _MusicRun] = {}
_sent_effects: dict[str, dict[str, Any]] = {}  # last custom effect body sent per host


def _showing(dev: Device) -> dict[str, Any] | None:
    """The custom effect this server sent, if it is still the one running on the strip."""
    body = _sent_effects.get(dev.host)
    running = dev.sys_info.get("lighting_effect") or {}
    if body and running.get("enable") and running.get("id") == body.get("id"):
        return body
    return None


async def _keep_session(run: _MusicRun) -> None:
    while True:
        await asyncio.sleep(music.REFRESH_SECONDS)
        try:
            run.sync.set_session(await registry.run(run.target, music.open_session))
        except Exception as e:  # noqa: BLE001 - keep trying; status shows the problem
            run.sync.error = f"session refresh failed: {type(e).__name__}: {e}"


async def _end_music(target: Target, *, put_back: bool = False) -> dict[str, Any] | None:
    """Stop music sync on the target's device; put_back restores what it showed before."""
    run = _music.pop(target[0].host, None)
    if run is None:
        return None
    if run.refresher is not None:
        run.refresher.cancel()
    await asyncio.to_thread(run.sync.stop)

    async def act(dev: Device) -> None:
        await music.close_session(dev)
        if put_back:
            await restore(dev, run.before)
            if run.effect and run.before.get("on"):
                await dev.modules[Module.LightEffect].set_custom_effect(run.effect)
                _sent_effects[dev.host] = run.effect

    result: dict[str, Any] = {"name": run.label, **run.sync.status(), "running": False}
    try:
        await registry.run(run.target, act)
    except Exception as e:  # noqa: BLE001
        result["warning"] = f"couldn't switch the strip's music mode off: {type(e).__name__}: {e}"
    return result


@tool(WRITE)
async def music_sync(
    device: str,
    colors: list[str | list[int]] | None = None,
    sensitivity: int = 3,
    brightness: int = 100,
    delay_ms: int = 0,
) -> dict[str, Any]:
    """Make a light strip pulse to whatever this PC is playing: Spotify, YouTube, games.

    Listens to the PC's speaker output (not a microphone), tracks the beat and tempo, and
    drives the strip's own music mode: a flash on each beat and a glow that follows the
    loudness in between. Runs in the background until stop_music_sync, any other change
    to that light, or the MCP server stopping.
    colors: colors to step through, one per beat. Default: automatic, following the
        music's mood (calm -> blue, building -> purple, intense -> red/orange).
    sensitivity: 1 (only strong beats) to 5 (reacts to more of the music).
    brightness: 1-100, the peak brightness of a beat.
    delay_ms: 0-1000, hold the light back to match a speaker that plays late
        (Bluetooth speakers are often 150-300 ms behind).
    """
    reason = music.audio_available()
    if reason:
        raise ValueError(reason)
    _check_int("sensitivity", sensitivity, 1, 5)
    _check_int("brightness", brightness, 1, 100)
    _check_int("delay_ms", delay_ms, 0, 1000)
    palette = [[h, s] for h, s, _ in parse_palette(colors)] if colors else None
    target = await _one(device)
    label = registry.label(target)
    previous = _music.get(target[0].host)
    if previous is not None:  # restarting with new settings: keep the original "before"
        await _end_music(target)

    async def act(dev: Device) -> tuple[int, dict[str, Any], dict[str, Any] | None, music.Session]:
        version = music.music_version(dev)
        if version is None:
            raise ValueError(f"{label} has no music mode (it works on Tapo light strips such as the L920).")
        before = previous.before if previous else snapshot(dev)
        effect = previous.effect if previous else _showing(dev)
        if not dev.is_on:
            await dev.turn_on()
        await stop_patterns(dev)  # music mode is reliable from a plain color
        return version, before, effect, await music.open_session(dev)

    version, before, effect, session = await registry.run(target, act)
    sync = music.MusicSync(
        target[0].host, version, palette=palette, brightness=brightness, sensitivity=sensitivity, delay_ms=delay_ms
    )
    sync.set_session(session)
    sync.start()
    await asyncio.sleep(1.5)
    if not sync.running:
        await registry.run(target, music.close_session)
        raise ValueError(f"Couldn't listen to this PC's audio output: {sync.error or 'capture stopped'}")
    run = _MusicRun(sync, target, label, before, effect)
    run.refresher = asyncio.create_task(_keep_session(run))
    _music[target[0].host] = run
    return {
        "device": label,
        **sync.status(),
        "note": "Play something on this PC; the strip flashes on each beat and glows with the loudness. "
        "stop_music_sync puts the light back as it was.",
    }


@tool(WRITE)
async def stop_music_sync(device: str | None = None) -> dict[str, Any]:
    """Stop music sync on one light strip (default: all) and put each light back as it was."""
    if device is None:
        targets = [run.target for run in list(_music.values())]
    else:
        targets = [await _one(device)]
    stopped = [r for t in targets if (r := await _end_music(t, put_back=True)) is not None]
    return {"stopped": stopped or ["music sync wasn't running"]}


# ---------------- energy ----------------


@tool(READ)
async def energy_usage(device: str) -> dict[str, Any]:
    """Live power draw and energy totals for plugs that measure energy (e.g. Tapo P110, Kasa KP115)."""
    target = await _one(device)

    async def act(dev: Device) -> dict[str, Any]:
        if Module.Energy not in dev.modules:
            raise ValueError(f"{dev.alias} doesn't measure energy.")
        e = dev.modules[Module.Energy]
        out: dict[str, Any] = {"name": dev.alias}
        for key, attr in (
            ("power_w", "current_consumption"),
            ("today_kwh", "consumption_today"),
            ("this_month_kwh", "consumption_this_month"),
            ("total_kwh", "consumption_total"),
            ("voltage_v", "voltage"),
            ("current_a", "current"),
        ):
            try:
                value = getattr(e, attr)
            except Exception:  # noqa: BLE001 - not every model reports every value
                continue
            if value is not None:
                out[key] = jsonable(value)
        return out

    return await registry.run(target, act)


# ---------------- scenes ----------------


async def _scene_targets(devices: list[str]) -> list[Target]:
    targets: list[Target] = []
    for rec, child in await registry.expand(devices):
        if child is None and rec.children:
            targets.extend((rec, c.id) for c in rec.children)  # power strips: each socket
        else:
            targets.append((rec, child))
    return targets


@tool(WRITE)
async def scene_save(name: str, devices: list[str] | None = None) -> dict[str, Any]:
    """Save the current state of devices (default: all) as a named scene, e.g. 'movie night'."""
    if not name.strip():
        raise ValueError("scene name is empty")
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for target in await _scene_targets(devices or ["all"]):
        label = registry.label(target)
        try:
            state = await registry.run(target, lambda d: _async(snapshot(d)))
        except Exception as e:  # noqa: BLE001
            errors.append({"name": label, "error": f"{type(e).__name__}: {e}"})
            continue
        rec, child = target
        entries.append({"name": label, "host": rec.host, "device_id": rec.device_id, "child_id": child, "state": state})
    scenes = load_scenes()
    scenes[name.strip()] = {"devices": entries}
    save_scenes(scenes)
    result: dict[str, Any] = {"saved": name.strip(), "devices": [e["name"] for e in entries]}
    if errors:
        result["skipped"] = errors
    return result


@tool(WRITE)
async def scene_apply(name: str) -> dict[str, Any]:
    """Restore a saved scene."""
    scenes = load_scenes()
    scene = next((v for k, v in scenes.items() if k.lower() == name.strip().lower()), None)
    if scene is None:
        raise ValueError(f"No scene '{name}'. Saved scenes: {', '.join(scenes) or 'none'}")

    async def one(entry: dict[str, Any]) -> dict[str, Any]:
        try:
            rec = next(
                (r for r in registry.records if entry.get("device_id") and r.device_id == entry["device_id"]),
                None,
            )
            if rec is None:  # not cached under its id (e.g. new IP): fall back to the address
                rec, _ = await registry.find(entry["host"])
            target: Target = (rec, entry.get("child_id"))
            await _end_music(target)
            await registry.run(target, lambda d: restore(d, entry["state"]))
            return {"name": entry["name"], "ok": True}
        except Exception as e:  # noqa: BLE001
            return {"name": entry["name"], "error": f"{type(e).__name__}: {e}"}

    return {"scene": name, "results": list(await asyncio.gather(*(one(e) for e in scene["devices"])))}


@tool(READ)
async def scene_list() -> dict[str, Any]:
    """Saved scenes and the devices in each."""
    return {name: [e["name"] for e in s.get("devices", [])] for name, s in load_scenes().items()}


@tool(DELETE)
async def scene_delete(name: str) -> dict[str, Any]:
    """Delete a saved scene (the devices themselves are not changed)."""
    scenes = load_scenes()
    key = next((k for k in scenes if k.lower() == name.strip().lower()), None)
    if key is None:
        raise ValueError(f"No scene '{name}'.")
    del scenes[key]
    save_scenes(scenes)
    return {"deleted": key}
