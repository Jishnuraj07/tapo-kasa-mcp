"""Command line: `tapo-kasa-mcp [serve | login | discover | music]`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys


def _quiet_logging() -> None:
    # stdout carries the MCP protocol; logs go to stderr and stay terse.
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    logging.getLogger("kasa").setLevel(logging.ERROR)


async def _discover() -> int:
    from .registry import Registry

    registry = Registry()
    try:
        found = await registry.discover()
    finally:
        await registry.close()
    if not found:
        print("No devices found.")
    for rec in found:
        print(f"{rec.alias:<28} {rec.host:<16} {rec.model:<10} {rec.device_type}")
        for child in rec.children:
            print(f"  - {child.alias:<24} (socket of {rec.alias})")
    for item in registry.unreachable:
        print(f"! {item['host']:<16} {item['reason']}")
    return 0 if found else 1


async def _music(device: str, colors: list[str] | None, sensitivity: int, brightness: int, delay_ms: int) -> int:
    from . import server

    try:
        started = await server.music_sync(
            device, colors, sensitivity=sensitivity, brightness=brightness, delay_ms=delay_ms
        )
    except Exception as e:  # noqa: BLE001
        print(f"Couldn't start: {e}")
        await server.registry.close()
        return 1
    print(f"Music sync on {started['device']}. Play something on this PC; Ctrl+C stops and restores the light.")
    try:
        while True:
            await asyncio.sleep(1)
            run = server._music.get(next(iter(server._music), ""))
            if run is None:
                break
            status = run.sync.status()
            tempo = f"{status['tempo_bpm']} BPM" if status.get("tempo_bpm") else "finding tempo"
            print(f"\r  beats: {status['beats']:<6} {tempo:<14} {status.get('error', '')}", end="", flush=True)
            if not status["running"]:
                print()
                break
    except asyncio.CancelledError:
        pass
    finally:
        print("\nStopping and putting the light back...")
        await server.stop_music_sync(device)
        await server.registry.close()
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tapo-kasa-mcp",
        description="MCP server for TP-Link Kasa and Tapo devices on your local network.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (the default)")
    sub.add_parser("login", help="store your TP-Link login in the system credential store")
    sub.add_parser("discover", help="scan the network and list the devices found")
    m = sub.add_parser("music", help="make a light strip pulse to whatever this PC is playing")
    m.add_argument("device", help="device name or IP, e.g. 'Bat Light'")
    m.add_argument("--colors", nargs="+", help="colors to step through per beat (default: follow the music's mood)")
    m.add_argument("--sensitivity", type=int, default=3, help="1 (strong beats only) to 5 (more beats)")
    m.add_argument("--brightness", type=int, default=100, help="peak brightness 1-100")
    m.add_argument("--delay", type=int, default=0, help="ms to hold the light back, for a speaker that plays late")
    args = parser.parse_args(argv)

    if args.command == "login":
        from .credentials import interactive_login

        try:
            interactive_login()
        except (KeyboardInterrupt, EOFError):
            print("\nCancelled. Nothing was changed.")
            sys.exit(1)
        return

    _quiet_logging()
    if args.command == "discover":
        sys.exit(asyncio.run(_discover()))
    if args.command == "music":
        try:
            sys.exit(asyncio.run(_music(args.device, args.colors, args.sensitivity, args.brightness, args.delay)))
        except KeyboardInterrupt:
            sys.exit(0)

    from .server import server

    server.run()


if __name__ == "__main__":
    main()
