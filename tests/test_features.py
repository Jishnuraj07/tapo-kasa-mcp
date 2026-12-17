import datetime as dt
from types import SimpleNamespace

import pytest
from kasa import Feature

from tapo_kasa_mcp.features import coerce, describe, jsonable, settable, visible

T, C = Feature.Type, Feature.Category


def feat(fid, ftype, category=C.Config, value=None, setter="set_x", lo=0, hi=100, choices=None):
    return SimpleNamespace(
        id=fid, name=fid.replace("_", " "), type=ftype, category=category, value=value,
        unit=None, attribute_setter=setter, minimum_value=lo, maximum_value=hi, choices=choices,
    )


def test_hidden_and_debug_visibility():
    assert not visible(feat("ssid", T.Sensor, C.Debug), include_debug=True)
    assert not visible(feat("device_id", T.Sensor, C.Debug), include_debug=True)
    assert not visible(feat("rssi", T.Sensor, C.Debug))
    assert visible(feat("rssi", T.Sensor, C.Debug), include_debug=True)
    assert visible(feat("brightness", T.Number, C.Primary))


def test_settable_rules():
    assert settable(feat("brightness", T.Number, C.Primary))
    assert settable(feat("light_preset", T.Choice))
    assert not settable(feat("reboot", T.Action, C.Debug))
    assert not settable(feat("check_latest_firmware", T.Action, C.Info))
    assert not settable(feat("auto_update_enabled", T.Switch))  # never let an agent disable updates
    assert not settable(feat("signal_level", T.Sensor, C.Info))
    assert not settable(feat("state", T.Switch, setter=None))


def test_coerce_switch():
    f = feat("led", T.Switch)
    assert coerce(f, "off") is False and coerce(f, "ON") is True and coerce(f, True) is True
    with pytest.raises(ValueError):
        coerce(f, "maybe")


def test_coerce_number_range():
    f = feat("strip_segments", T.Number, lo=0, hi=50)
    assert coerce(f, "30") == 30
    for bad in (51, -1, "x", True):
        with pytest.raises(ValueError):
            coerce(f, bad)


def test_coerce_choice_case_insensitive():
    f = feat("light_preset", T.Choice, choices=["Not set", "Light preset 1"])
    assert coerce(f, "light PRESET 1") == "Light preset 1"
    with pytest.raises(ValueError):
        coerce(f, "preset 9")


def test_blocked_feature_cannot_be_set():
    with pytest.raises(ValueError):
        coerce(feat("auto_update_enabled", T.Switch), False)


def test_describe_and_jsonable():
    d = describe(feat("strip_segments", T.Number, value=50, lo=0, hi=50))
    assert d == {"id": "strip_segments", "name": "strip segments", "type": "Number", "settable": True,
                 "value": 50, "range": [0, 50]}
    assert jsonable(dt.datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05"
    assert jsonable((1, 2, 3)) == [1, 2, 3]
