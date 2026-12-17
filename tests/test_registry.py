import json

import pytest
from kasa import Credentials, DeviceConfig

from tapo_kasa_mcp import registry as reg
from tapo_kasa_mcp.registry import ChildRecord, DeviceNotFound, DeviceRecord, Registry, connection_params

CONN = {"device_family": "SMART.TAPOBULB", "encryption_type": "KLAP", "login_version": 2,
        "https": False, "http_port": 80}


def test_connection_params_never_contain_credentials():
    cfg = DeviceConfig.from_dict({"host": "192.0.2.10", "connection_type": CONN})
    cfg.credentials = Credentials("someone@example.com", "s3cret-pw")
    params = connection_params(cfg)
    text = json.dumps(params)
    assert "s3cret-pw" not in text and "someone@example.com" not in text and "credentials" not in text
    assert params["device_family"] == "SMART.TAPOBULB"
    # ...and it round-trips into a usable config
    again = DeviceConfig.from_dict({"host": "192.0.2.10", "connection_type": params})
    assert again.connection_type == cfg.connection_type


def rec(host, alias, dtype="Plug", device_id="", children=()):
    return DeviceRecord(host=host, alias=alias, model="M", device_type=dtype, device_id=device_id or host,
                        connection=CONN, children=[ChildRecord(*c) for c in children])


@pytest.fixture
def registry():
    r = Registry()
    r._records = {
        x.host: x
        for x in (
            rec("192.0.2.2", "Bat Light", "LightStrip"),
            rec("192.0.2.3", "Desk Lamp", "Bulb"),
            rec("192.0.2.4", "Office Strip", "Strip", children=[("c1", "Monitor", "StripSocket"),
                                                                 ("c2", "Desk Fan", "StripSocket")]),
        )
    }
    return r


def test_resolve_exact_partial_host_and_child(registry):
    assert registry.resolve("bat light")[0].alias == "Bat Light"
    assert registry.resolve("  BAT  ")[0].alias == "Bat Light"
    assert registry.resolve("192.0.2.3")[0].alias == "Desk Lamp"
    r, child = registry.resolve("monitor")
    assert r.alias == "Office Strip" and child == "c1"
    assert registry.label((r, child)) == "Office Strip / Monitor"


def test_resolve_ambiguous_and_missing(registry):
    with pytest.raises(DeviceNotFound, match="several devices"):
        registry.resolve("desk")  # Desk Lamp and Desk Fan
    with pytest.raises(DeviceNotFound, match="No device named"):
        registry.resolve("garage")


def test_exact_name_beats_partial(registry):
    registry._records["192.0.2.5"] = rec("192.0.2.5", "Desk", "Plug")
    assert registry.resolve("desk")[0].alias == "Desk"


def test_groups(registry):
    import asyncio

    lights = asyncio.run(registry.expand(["lights"]))
    assert sorted(r.alias for r, _ in lights) == ["Bat Light", "Desk Lamp"]
    every = asyncio.run(registry.expand(["all", "bat light"]))
    assert len(every) == 3  # duplicates removed
    plugs = asyncio.run(registry.expand(["plugs"]))
    assert [r.alias for r, _ in plugs] == ["Office Strip"]


def test_moved_device_replaces_stale_entry(registry):
    registry._remember(rec("192.0.2.99", "Bat Light", "LightStrip", device_id="192.0.2.2"), None)
    assert "192.0.2.2" not in registry._records and "192.0.2.99" in registry._records


def test_cache_round_trip(registry, tmp_path, monkeypatch):
    monkeypatch.setenv("TAPO_KASA_MCP_HOME", str(tmp_path))
    registry._save()
    saved = json.loads((tmp_path / reg.CACHE_FILE).read_text())
    assert {d["alias"] for d in saved} == {"Bat Light", "Desk Lamp", "Office Strip"}
    assert Registry().resolve("monitor")[1] == "c1"


def test_discovery_targets_env(monkeypatch):
    monkeypatch.setenv("TAPO_KASA_DISCOVERY_TARGETS", "192.168.1.255, 10.0.0.255")
    assert reg.broadcast_targets() == ["192.168.1.255", "10.0.0.255"]


def test_discovery_targets_default_includes_global_broadcast(monkeypatch):
    monkeypatch.delenv("TAPO_KASA_DISCOVERY_TARGETS", raising=False)
    targets = reg.broadcast_targets()
    assert targets[-1] == "255.255.255.255"
    assert all(t.count(".") == 3 for t in targets)
