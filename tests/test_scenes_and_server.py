import asyncio

import pytest
from kasa import Module

from tapo_kasa_mcp import scenes, server


class FakeLight:
    def __init__(self, caps):
        self.caps, self.calls = caps, []
        self.brightness, self.hsv, self.color_temp = 50, (184, 9, 50), 0

    def has_feature(self, attr):
        return attr in self.caps

    async def set_hsv(self, h, s, v):
        self.calls.append(("hsv", h, s, v))

    async def set_color_temp(self, k, brightness=None):
        self.calls.append(("kelvin", k, brightness))

    async def set_brightness(self, b):
        self.calls.append(("brightness", b))


class FakeEffect:
    LIGHT_EFFECTS_OFF = "Off"

    def __init__(self):
        self.effect, self.effect_list, self.calls = "Off", ["Off", "Aurora"], []

    async def set_effect(self, name, brightness=None):
        self.calls.append((name, brightness))
        self.effect = name


class FakeDevice:
    def __init__(self, on=True):
        self.alias, self.is_on, self.calls = "Fake", on, []
        self.light, self.fx = FakeLight({"brightness", "hsv", "color_temp"}), FakeEffect()
        ct = type("CT", (), {"valid_temperature_range": (2500, 6500)})()
        self.modules = {Module.Light: self.light, Module.LightEffect: self.fx, Module.ColorTemperature: ct}

    async def turn_on(self):
        self.calls.append("on")
        self.is_on = True

    async def turn_off(self):
        self.calls.append("off")
        self.is_on = False


def test_snapshot():
    dev = FakeDevice()
    dev.fx.effect = "Aurora"
    assert scenes.snapshot(dev) == {"on": True, "light": {"brightness": 50, "hsb": [184, 9, 50], "effect": "Aurora"}}


def test_restore_off():
    dev = FakeDevice(on=True)
    asyncio.run(scenes.restore(dev, {"on": False}))
    assert dev.calls == ["off"]


def test_restore_effect():
    dev = FakeDevice(on=False)
    asyncio.run(scenes.restore(dev, {"on": True, "light": {"brightness": 40, "effect": "Aurora"}}))
    assert dev.calls == ["on"] and dev.fx.calls == [("Aurora", 40)] and dev.light.calls == []


def test_restore_color_stops_effect_first():
    dev = FakeDevice()
    dev.fx.effect = "Aurora"
    asyncio.run(scenes.restore(dev, {"on": True, "light": {"brightness": 70, "hsb": [30, 100, 70]}}))
    assert dev.fx.calls == [("Off", None)]
    assert dev.light.calls == [("hsv", 30, 100, 70)]


def test_restore_white_temperature():
    dev = FakeDevice()
    asyncio.run(scenes.restore(dev, {"on": True, "light": {"brightness": 30, "kelvin": 2700}}))
    assert dev.light.calls == [("kelvin", 2700, 30)]


def test_tools_registered_with_annotations():
    tools = {t.name: t for t in asyncio.run(server.server.list_tools())}
    assert set(tools) == {
        "list_devices", "device_status", "list_features", "set_feature", "set_power", "set_light",
        "list_effects", "set_effect", "custom_effect", "segment_colors", "energy_usage",
        "scene_save", "scene_apply", "scene_list", "scene_delete",
    }
    for name in ("list_devices", "device_status", "list_features", "list_effects", "energy_usage", "scene_list"):
        assert tools[name].annotations.read_only_hint is True, name
    assert tools["scene_delete"].annotations.destructive_hint is True


@pytest.mark.parametrize(
    "kwargs",
    [{"color": "notacolor"}, {"brightness": 0}, {"brightness": 101}, {"color": "red", "color_temp": 2700}],
)
def test_set_light_validates_before_touching_the_network(kwargs):
    with pytest.raises(ValueError):
        asyncio.run(server.set_light("anything", **kwargs))


def test_custom_effect_rejects_unknown_style():
    with pytest.raises(ValueError, match="flow"):
        asyncio.run(server.custom_effect("anything", ["red"], style="strobe"))


def test_scene_round_trip_without_devices():
    scenes.save_scenes({"Movie": {"devices": [{"name": "Fake"}]}})
    assert asyncio.run(server.scene_list()) == {"Movie": ["Fake"]}
    assert asyncio.run(server.scene_delete("movie")) == {"deleted": "Movie"}
    with pytest.raises(ValueError):
        asyncio.run(server.scene_apply("Movie"))


def test_tool_errors_reach_the_agent_as_readable_messages():
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    with pytest.raises(ToolError) as info:
        asyncio.run(server.server.call_tool("set_light", {"device": "x", "color": "notacolor"}))
    assert not isinstance(info.value, UnexpectedToolError)
    assert "unknown color" in str(info.value)
