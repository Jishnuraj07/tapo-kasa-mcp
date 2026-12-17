"""Generic access to python-kasa "features", which every device type exposes.

This is what makes the server work for plugs, bulbs, strips, switches and hub
sensors alike. Guard-rails:
- identifiers that reveal your network or device (device_id, ssid, mac) are never shown;
- debug features are hidden unless asked for;
- only switches, numbers and choices can be set (no actions such as reboot or
  firmware checks), and firmware auto-update cannot be turned off.
"""

from __future__ import annotations

import datetime as dt
import enum
from typing import Any

from kasa import Feature

HIDDEN = {"device_id", "ssid", "mac"}
BLOCKED = {"auto_update_enabled"}
SETTABLE_TYPES = {Feature.Type.Switch, Feature.Type.Number, Feature.Type.Choice}


def jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return value.name
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    return str(value)


def visible(feature: Feature, include_debug: bool = False) -> bool:
    if feature.id in HIDDEN:
        return False
    return include_debug or feature.category != Feature.Category.Debug


def settable(feature: Feature) -> bool:
    return (
        feature.type in SETTABLE_TYPES
        and feature.category != Feature.Category.Debug
        and feature.id not in BLOCKED
        and feature.attribute_setter is not None
    )


def describe(feature: Feature) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": feature.id,
        "name": feature.name,
        "type": feature.type.name,
        "settable": settable(feature),
    }
    try:
        out["value"] = None if feature.type == Feature.Type.Action else jsonable(feature.value)
    except Exception as e:  # noqa: BLE001 - one broken getter must not hide the rest
        out["value_error"] = str(e)
    try:
        if feature.unit:
            out["unit"] = feature.unit
    except Exception:  # noqa: BLE001
        pass
    if feature.type == Feature.Type.Number:
        out["range"] = [feature.minimum_value, feature.maximum_value]
    elif feature.type == Feature.Type.Choice:
        out["choices"] = list(feature.choices or [])
    return out


def coerce(feature: Feature, value: Any) -> Any:
    """Validate and convert an agent-supplied value for `feature`."""
    if not settable(feature):
        raise ValueError(f"'{feature.id}' can't be changed through this tool.")
    if feature.type == Feature.Type.Switch:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("on", "true", "1", "yes"):
            return True
        if text in ("off", "false", "0", "no"):
            return False
        raise ValueError(f"'{feature.id}' is a switch: use true/false or on/off, got {value!r}")
    if feature.type == Feature.Type.Number:
        try:
            number = int(value) if not isinstance(value, bool) else None
        except (TypeError, ValueError):
            number = None
        if number is None:
            raise ValueError(f"'{feature.id}' needs a whole number, got {value!r}")
        lo, hi = feature.minimum_value, feature.maximum_value
        if not lo <= number <= hi:
            raise ValueError(f"'{feature.id}' must be between {lo} and {hi}, got {number}")
        return number
    choices = list(feature.choices or [])
    for choice in choices:
        if str(choice).lower() == str(value).strip().lower():
            return choice
    raise ValueError(f"'{feature.id}' must be one of {choices}, got {value!r}")
