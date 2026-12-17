"""Find devices, remember how to reach them, and run actions on them.

Discovery uses UDP broadcast on every local subnet (repeated a few times,
because broadcast replies get lost on busy Wi-Fi). After that, each device is
reached over TCP from its cached connection parameters, so day-to-day use does
not depend on UDP at all.

The cache (~/.tapo-kasa-mcp/devices.json) holds addresses, names and the
connection type of each device. It never holds credentials.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

import ifaddr
from kasa import Device, DeviceConfig, Discover
from kasa.exceptions import AuthenticationError, UnsupportedDeviceError, UnsupportedEncryptionError

from .credentials import SetupError, require_credentials
from .storage import load_json, save_json

log = logging.getLogger(__name__)
T = TypeVar("T")

CACHE_FILE = "devices.json"
LIGHT_TYPES = {"Bulb", "LightStrip", "Dimmer"}
PLUG_TYPES = {"Plug", "Strip", "StripSocket", "WallSwitch"}
GROUPS = {
    "all": None,
    "everything": None,
    "lights": LIGHT_TYPES,
    "all lights": LIGHT_TYPES,
    "plugs": PLUG_TYPES,
    "all plugs": PLUG_TYPES,
}


class DeviceNotFound(ValueError):
    pass


@dataclass
class ChildRecord:
    id: str
    alias: str
    device_type: str


@dataclass
class DeviceRecord:
    host: str
    alias: str
    model: str
    device_type: str
    device_id: str
    connection: dict[str, Any]
    children: list[ChildRecord] = field(default_factory=list)

    @classmethod
    def from_device(cls, dev: Device) -> DeviceRecord:
        return cls(
            host=dev.host,
            alias=dev.alias or dev.host,
            model=dev.model,
            device_type=dev.device_type.name,
            device_id=str(getattr(dev, "device_id", "") or ""),
            connection=connection_params(dev.config),
            children=[
                ChildRecord(c.device_id, c.alias or c.device_id, c.device_type.name) for c in dev.children
            ],
        )

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DeviceRecord:
        return cls(
            host=data["host"],
            alias=data["alias"],
            model=data["model"],
            device_type=data["device_type"],
            device_id=data.get("device_id", ""),
            connection=data["connection"],
            children=[ChildRecord(**c) for c in data.get("children", [])],
        )

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


Target = tuple[DeviceRecord, "str | None"]  # (device, child id or None)


def connection_params(config: DeviceConfig) -> dict[str, Any]:
    """How to reach a device. DeviceConfig.to_dict() would include credentials; this never does."""
    return config.connection_type.to_dict()


def broadcast_targets() -> list[str]:
    """Broadcast address of every private IPv4 subnet this machine is on."""
    env = os.environ.get("TAPO_KASA_DISCOVERY_TARGETS")
    if env:
        return [t.strip() for t in env.split(",") if t.strip()]
    targets: list[str] = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if not isinstance(ip.ip, str):  # IPv6 entries are tuples
                continue
            try:
                iface = ipaddress.IPv4Interface(f"{ip.ip}/{ip.network_prefix}")
            except ValueError:
                continue
            addr = iface.ip
            if addr.is_loopback or addr.is_link_local or not addr.is_private:
                continue
            if not 16 <= iface.network.prefixlen <= 30:
                continue
            bcast = str(iface.network.broadcast_address)
            if bcast not in targets:
                targets.append(bcast)
    targets.append("255.255.255.255")
    return targets


def static_hosts() -> list[str]:
    return [h.strip() for h in os.environ.get("TAPO_KASA_HOSTS", "").split(",") if h.strip()]


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text.strip())
        return True
    except ValueError:
        return False


async def _close(dev: Device | None) -> None:
    if dev is not None:
        try:
            await dev.disconnect()
        except Exception:  # noqa: BLE001 - best effort
            pass


async def _probe(host: str, credentials, timeout: int = 5) -> Device | None:
    """Reach one known address: UDP discovery first, then TCP with every connection type."""
    try:
        dev = await Discover.discover_single(host, credentials=credentials, discovery_timeout=timeout)
        if dev is not None:
            return dev
    except AuthenticationError:
        raise
    except Exception as e:  # noqa: BLE001 - UDP is often filtered; fall back to TCP
        log.debug("UDP probe of %s failed: %s", host, e)
    return await Discover.try_connect_all(host, credentials=credentials, timeout=timeout)


class Registry:
    def __init__(self) -> None:
        self._records: dict[str, DeviceRecord] = {}
        self._devices: dict[str, Device] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._discover_lock = asyncio.Lock()
        self.unreachable: list[dict[str, str]] = []
        for data in load_json(CACHE_FILE, []):
            try:
                rec = DeviceRecord.from_json(data)
            except (KeyError, TypeError):
                continue
            self._records[rec.host] = rec

    # ---------- discovery ----------

    @property
    def records(self) -> list[DeviceRecord]:
        return sorted(self._records.values(), key=lambda r: r.alias.lower())

    async def discover(self, *, rounds: int = 3, timeout: int = 4) -> list[DeviceRecord]:
        creds = require_credentials()
        async with self._discover_lock:
            found: dict[str, Device] = {}
            unreachable: dict[str, dict[str, str]] = {}

            async def on_unsupported(exc: UnsupportedDeviceError) -> None:
                host = str(exc.host or "?")
                if isinstance(exc, UnsupportedEncryptionError):
                    reason = (
                        f"uses {exc.encryption_type} login, which is not supported yet. "
                        "Try turning on Third-Party Compatibility in the Tapo app."
                    )
                else:
                    reason = f"unsupported: {exc}"
                unreachable[host] = {"host": host, "reason": reason}

            for _ in range(rounds):
                before = len(found)
                for target in broadcast_targets():
                    try:
                        result = await Discover.discover(
                            target=target,
                            credentials=creds,
                            discovery_timeout=timeout,
                            on_unsupported=on_unsupported,
                        )
                    except Exception as e:  # noqa: BLE001 - one bad interface must not stop discovery
                        log.debug("discovery on %s failed: %s", target, e)
                        continue
                    for host, dev in result.items():
                        if host in found:
                            await _close(dev)
                        else:
                            found[host] = dev
                if found and len(found) == before:
                    break

            for host in static_hosts():
                if host not in found:
                    try:
                        dev = await _probe(host, creds, timeout)
                    except Exception as e:  # noqa: BLE001
                        unreachable[host] = {"host": host, "reason": f"no answer: {type(e).__name__}: {e}"}
                        continue
                    if dev is None:
                        unreachable[host] = {"host": host, "reason": "no TP-Link device answered"}
                    else:
                        found[host] = dev

            added: list[DeviceRecord] = []
            for host, dev in found.items():
                try:
                    await dev.update()
                except AuthenticationError:
                    unreachable[host] = {
                        "host": host,
                        "reason": "login rejected: check the stored TP-Link login "
                        "(`tapo-kasa-mcp login`) and that Third-Party Compatibility is on",
                    }
                    await _close(dev)
                    continue
                except Exception as e:  # noqa: BLE001
                    unreachable[host] = {"host": host, "reason": f"{type(e).__name__}: {e}"}
                    await _close(dev)
                    continue
                self._remember(DeviceRecord.from_device(dev), dev)
                added.append(self._records[host])
                unreachable.pop(host, None)

            self.unreachable = list(unreachable.values())
            self._save()
            return added

    def _remember(self, rec: DeviceRecord, dev: Device | None) -> None:
        # A device that moved to a new IP: forget the stale entry.
        if rec.device_id:
            for host, old in list(self._records.items()):
                if host != rec.host and old.device_id == rec.device_id:
                    del self._records[host]
                    stale = self._devices.pop(host, None)
                    if stale is not None:
                        asyncio.ensure_future(_close(stale))
        self._records[rec.host] = rec
        if dev is not None:
            previous = self._devices.get(rec.host)
            if previous is not None and previous is not dev:
                asyncio.ensure_future(_close(previous))
            self._devices[rec.host] = dev

    def _save(self) -> None:
        save_json(CACHE_FILE, [r.to_json() for r in self._records.values()])

    # ---------- name resolution ----------

    def resolve(self, name: str) -> Target:
        key = " ".join(name.strip().lower().split())
        if not key:
            raise DeviceNotFound("device name is empty")
        for rec in self._records.values():
            if rec.host == key:
                return rec, None
        candidates: list[tuple[str, Target]] = []
        for rec in self._records.values():
            candidates.append((rec.alias, (rec, None)))
            candidates.extend((c.alias, (rec, c.id)) for c in rec.children)
        for match in (lambda alias: alias.lower() == key, lambda alias: key in alias.lower()):
            hits = [t for alias, t in candidates if match(alias)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                names = ", ".join(sorted({self.label(t) for t in hits}))
                raise DeviceNotFound(f"'{name}' matches several devices: {names}. Use the full name.")
        raise DeviceNotFound(
            f"No device named '{name}'. Call list_devices (with refresh=true to rescan the network)."
        )

    async def find(self, name: str) -> Target:
        try:
            return self.resolve(name)
        except DeviceNotFound:
            if _is_ip(name):
                return await self._add_host(name.strip()), None
            if self._discover_lock.locked():
                raise
            await self.discover()
            return self.resolve(name)

    async def expand(self, names: list[str]) -> list[Target]:
        """Resolve names, plus the groups 'all', 'lights' and 'plugs'."""
        if not self._records:
            await self.discover()
        out: list[Target] = []
        for name in names:
            key = " ".join(name.strip().lower().split())
            if key in GROUPS:
                kinds = GROUPS[key]
                out.extend((r, None) for r in self.records if kinds is None or r.device_type in kinds)
            else:
                out.append(await self.find(name))
        unique: dict[tuple[str, str | None], Target] = {}
        for rec, child in out:
            unique.setdefault((rec.host, child), (rec, child))
        return list(unique.values())

    def label(self, target: Target) -> str:
        rec, child_id = target
        if child_id is None:
            return rec.alias
        child = next((c for c in rec.children if c.id == child_id), None)
        return f"{rec.alias} / {child.alias if child else child_id}"

    async def _add_host(self, host: str) -> DeviceRecord:
        creds = require_credentials()
        try:
            dev = await _probe(host, creds)
        except AuthenticationError as e:
            raise SetupError("The device rejected the stored TP-Link login.") from e
        except Exception as e:  # noqa: BLE001
            raise DeviceNotFound(f"No TP-Link device answered at {host}: {e}") from e
        if dev is None:
            raise DeviceNotFound(f"No TP-Link device answered at {host}.")
        await dev.update()
        rec = DeviceRecord.from_device(dev)
        self._remember(rec, dev)
        self._save()
        return rec

    # ---------- running actions ----------

    async def _connect(self, rec: DeviceRecord) -> Device:
        dev = self._devices.get(rec.host)
        if dev is None:
            config = DeviceConfig.from_dict({"host": rec.host, "timeout": 5, "connection_type": rec.connection})
            config.credentials = require_credentials()
            dev = await Device.connect(config=config)
            self._devices[rec.host] = dev
        return dev

    async def _drop(self, host: str) -> None:
        await _close(self._devices.pop(host, None))

    async def run(self, target: Target, action: Callable[[Device], Awaitable[T]]) -> T:
        """Run `action` on a freshly updated device, reconnecting once if the link dropped."""
        rec, child_id = target
        lock = self._locks.setdefault(rec.host, asyncio.Lock())
        async with lock:
            for attempt in (1, 2):
                try:
                    dev = await self._connect(rec)
                    await dev.update()
                    if child_id is not None:
                        dev = next((c for c in dev.children if c.device_id == child_id), None)
                        if dev is None:
                            raise DeviceNotFound(f"{self.label(target)} is no longer reported by its parent.")
                    return await action(dev)
                except (SetupError, ValueError):
                    raise
                except AuthenticationError as e:
                    await self._drop(rec.host)
                    raise SetupError(
                        "The device rejected the stored TP-Link login. Re-run `tapo-kasa-mcp login`, keep "
                        "Third-Party Compatibility on in the Tapo app, and try power-cycling the device."
                    ) from e
                except Exception:
                    await self._drop(rec.host)
                    if attempt == 2:
                        raise
        raise AssertionError("unreachable")

    async def close(self) -> None:
        for host in list(self._devices):
            await self._drop(host)
