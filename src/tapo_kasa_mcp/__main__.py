"""Command line: `tapo-kasa-mcp [serve | login | discover]`."""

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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tapo-kasa-mcp",
        description="MCP server for TP-Link Kasa and Tapo devices on your local network.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (the default)")
    sub.add_parser("login", help="store your TP-Link login in the system credential store")
    sub.add_parser("discover", help="scan the network and list the devices found")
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

    from .server import server

    server.run()


if __name__ == "__main__":
    main()
