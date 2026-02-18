"""Technitium DNS API client and connection configuration utilities."""

from __future__ import annotations

import ipaddress
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import requests  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - exercised in dependency-light envs
    requests = None  # type: ignore

try:
    import yaml  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - exercised in dependency-light envs
    yaml = None  # type: ignore

DEFAULT_REQUEST_TIMEOUT_MS = 5000
MAX_BYPASS_ENTRIES = 255


class ApiError(Exception):
    """Raised when Technitium API interactions fail."""


@dataclass(frozen=True)
class TechnitiumConnection:
    base_url: str
    token: str
    timeout_ms: int = DEFAULT_REQUEST_TIMEOUT_MS


def _check_file_mode(path: Path, expected_mode: int) -> None:
    try:
        actual_mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError as exc:
        raise ValueError(f"missing file: {path}") from exc
    except OSError as exc:
        raise ValueError(f"cannot stat file {path}: {exc}") from exc

    if actual_mode != expected_mode:
        raise ValueError(
            f"{path} must have mode {oct(expected_mode)} but has {oct(actual_mode)}"
        )


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"missing file: {path}") from exc
    except OSError as exc:
        raise ValueError(f"cannot read file {path}: {exc}") from exc

    if yaml is not None:
        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ValueError(f"invalid YAML in {path}: {exc}") from exc
    else:
        # JSON is valid YAML; this fallback keeps the module testable offline.
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"PyYAML is not installed and {path} is not valid JSON; install PyYAML"
            ) from exc

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a top-level mapping")
    return data


def _require_str(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path}: '{key}' must be a non-empty string")
    return value.strip()


def _optional_int(data: dict[str, Any], key: str, default: int, path: Path) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or value <= 0:
        raise ValueError(f"{path}: '{key}' must be a positive integer")
    return value


def load_technitium_connection_config(path: str) -> TechnitiumConnection:
    """Load Technitium connection settings from config.yaml (minimal schema)."""
    config_path = Path(path)
    _check_file_mode(config_path, 0o600)
    data = _load_yaml(config_path)

    base_url = _require_str(data, "technitium_base_url", config_path).rstrip("/")
    token = _require_str(data, "technitium_api_token", config_path)
    timeout_ms = _optional_int(
        data,
        "request_timeout_ms",
        DEFAULT_REQUEST_TIMEOUT_MS,
        config_path,
    )

    return TechnitiumConnection(base_url=base_url, token=token, timeout_ms=timeout_ms)


def _normalize_ipv4_entries(values: list[str], allow_cidr: bool) -> tuple[str, ...]:
    seen: set[str] = set()
    normalized: list[str] = []

    for value in values:
        token = value.strip()
        if "/" in token:
            if not allow_cidr:
                raise ApiError(f"CIDR entry not allowed: '{value}'")

            try:
                network = ipaddress.ip_network(token, strict=False)
            except ValueError as exc:
                raise ApiError(f"invalid CIDR '{value}'") from exc

            if not isinstance(network, ipaddress.IPv4Network):
                raise ApiError(f"IPv6 entry not supported: '{value}'")

            ips_iter = network if network.prefixlen >= 31 else network.hosts()
            for ip in ips_iter:
                ip_text = str(ip)
                if ip_text not in seen:
                    seen.add(ip_text)
                    normalized.append(ip_text)
            continue

        try:
            ip = ipaddress.IPv4Address(token)
        except ipaddress.AddressValueError as exc:
            raise ApiError(f"invalid IPv4 '{value}'") from exc

        ip_text = str(ip)
        if ip_text not in seen:
            seen.add(ip_text)
            normalized.append(ip_text)

    return tuple(sorted(normalized, key=lambda ip: int(ipaddress.IPv4Address(ip))))


def _compact_ipv4_entries(values: tuple[str, ...]) -> list[str]:
    addresses = [ipaddress.IPv4Address(value) for value in values]
    collapsed = ipaddress.collapse_addresses(addresses)

    entries: list[str] = []
    for network in collapsed:
        if network.prefixlen == 32:
            entries.append(str(network.network_address))
        else:
            entries.append(str(network))

    return entries


def _normalize_bypass_value(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()

    tokens: list[str] = []
    if isinstance(value, str):
        tokens = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                tokens.append(item.strip())
    else:
        raise ApiError("unexpected blockingBypassList format from API")

    return _normalize_ipv4_entries(tokens, allow_cidr=True)


class TechnitiumClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_ms: int,
        session: Any | None = None,
    ) -> None:
        if session is None and requests is None:
            raise ApiError("requests package is required when no custom HTTP session is provided")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout_ms / 1000.0
        self.session = session or requests.Session()  # type: ignore[union-attr]

    def _request(
        self,
        path: str,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        all_params = {"token": self.token}
        if params:
            all_params.update(params)

        url = f"{self.base_url}{path}"
        try:
            response = self.session.request(
                method=method,
                url=url,
                params=all_params,
                json=json_body,
                timeout=self.timeout,
            )
        except Exception as exc:
            raise ApiError(f"request failed for {path}: {exc}") from exc

        if response.status_code >= 400:
            raise ApiError(f"HTTP {response.status_code} from {path}: {response.text[:200]}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(f"non-JSON response from {path}") from exc

        status = payload.get("status")
        if status != "ok":
            message = payload.get("errorMessage") or f"status={status}"
            raise ApiError(f"API error at {path}: {message}")

        response_data = payload.get("response")
        if response_data is None:
            return {}
        if not isinstance(response_data, dict):
            raise ApiError(f"unexpected response object from {path}")
        return response_data

    def get_settings(self) -> dict[str, Any]:
        return self._request("/api/settings/get")

    def get_blocking_state(self) -> tuple[tuple[str, ...], bool]:
        settings = self.get_settings()
        bypass = _normalize_bypass_value(settings.get("blockingBypassList"))
        enable_blocking = bool(settings.get("enableBlocking", False))
        return bypass, enable_blocking

    def set_blocking_bypass_list(self, bypass_ips: tuple[str, ...]) -> None:
        compact_entries = _compact_ipv4_entries(bypass_ips)
        if len(compact_entries) > MAX_BYPASS_ENTRIES:
            raise ApiError(
                "blockingBypassList exceeds Technitium limit after compaction "
                f"({len(compact_entries)} > {MAX_BYPASS_ENTRIES})"
            )

        self._request(
            "/api/settings/set",
            method="POST",
            json_body={"enableBlocking": True, "blockingBypassList": compact_entries},
        )

    def reload_block_lists_if_supported(self) -> None:
        self._request("/api/settings/forceUpdateBlockLists", method="POST")
