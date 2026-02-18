#!/usr/bin/env python3
"""Standalone Technitium API CLI for introspection and manual operations."""

from __future__ import annotations

import argparse
import ipaddress
import json
from typing import Any

from technitium_client import (
    ApiError,
    TechnitiumClient,
    TechnitiumConnection,
    load_technitium_connection_config,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Technitium API introspection CLI")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--base-url", help="Override technitium_base_url")
    parser.add_argument("--token", help="Override technitium_api_token")
    parser.add_argument("--timeout-ms", type=int, help="Override request timeout in ms")

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("health", help="Check API connectivity and auth")
    subparsers.add_parser("get-state", help="Get blocking enabled state and bypass list")

    set_bypass = subparsers.add_parser("set-bypass", help="Set full bypass list")
    set_bypass.add_argument(
        "--ip",
        action="append",
        required=True,
        help="IPv4 or IPv4 CIDR. Repeatable.",
    )

    subparsers.add_parser("reload-blocklists", help="Trigger block list reload")
    return parser


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True))


def _resolve_connection(args: argparse.Namespace) -> TechnitiumConnection:
    connection = load_technitium_connection_config(args.config)

    base_url = args.base_url.strip().rstrip("/") if args.base_url else connection.base_url
    token = args.token.strip() if args.token else connection.token
    timeout_ms = args.timeout_ms if args.timeout_ms is not None else connection.timeout_ms

    if not base_url:
        raise ValueError("technitium base URL is required")
    if not token:
        raise ValueError("technitium API token is required")
    if timeout_ms <= 0:
        raise ValueError("timeout must be a positive integer")

    return TechnitiumConnection(base_url=base_url, token=token, timeout_ms=timeout_ms)


def _expand_ips(ip_values: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    expanded: list[str] = []

    for value in ip_values:
        if not isinstance(value, str):
            raise ValueError("IP value must be a string")
        token = value.strip()
        if not token:
            raise ValueError("IP value cannot be empty")

        if "/" in token:
            try:
                network = ipaddress.ip_network(token, strict=False)
            except ValueError as exc:
                raise ValueError(f"invalid CIDR '{value}'") from exc

            if not isinstance(network, ipaddress.IPv4Network):
                raise ValueError(f"IPv6 CIDR is not supported: '{value}'")

            ips_iter = network if network.prefixlen >= 31 else network.hosts()
            for ip in ips_iter:
                ip_text = str(ip)
                if ip_text not in seen:
                    seen.add(ip_text)
                    expanded.append(ip_text)
            continue

        try:
            ip = ipaddress.IPv4Address(token)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"invalid IPv4 '{value}'") from exc

        ip_text = str(ip)
        if ip_text not in seen:
            seen.add(ip_text)
            expanded.append(ip_text)

    return tuple(sorted(expanded, key=lambda ip: int(ipaddress.IPv4Address(ip))))


def _run_command(args: argparse.Namespace, client: TechnitiumClient) -> dict[str, Any]:
    if args.command == "health":
        client.get_settings()
        return {"ok": True, "base_url": client.base_url, "authenticated": True}

    if args.command == "get-state":
        bypass_ips, enable_blocking = client.get_blocking_state()
        return {
            "enable_blocking": enable_blocking,
            "bypass_ips": list(bypass_ips),
            "bypass_count": len(bypass_ips),
        }

    if args.command == "set-bypass":
        bypass_ips = _expand_ips(args.ip)
        client.set_blocking_bypass_list(bypass_ips)
        return {
            "applied": True,
            "bypass_ips": list(bypass_ips),
            "bypass_count": len(bypass_ips),
        }

    if args.command == "reload-blocklists":
        client.reload_block_lists_if_supported()
        return {"reloaded": True}

    raise ValueError(f"unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    base_url_hint = args.base_url.strip().rstrip("/") if args.base_url else ""

    try:
        connection = _resolve_connection(args)
        base_url_hint = connection.base_url

        client = TechnitiumClient(
            base_url=connection.base_url,
            token=connection.token,
            timeout_ms=connection.timeout_ms,
        )
        result = _run_command(args, client)
        _emit(result)
        return 0
    except (ApiError, ValueError) as exc:
        if args.command == "health":
            _emit({"ok": False, "error": str(exc), "base_url": base_url_hint})
        else:
            _emit({"error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
