#!/usr/bin/env python3
"""Scheduled DNS blocking controller for Technitium DNS Server."""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import logging
import re
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - exercised in dependency-light envs
    yaml = None  # type: ignore

from technitium_client import ApiError, TechnitiumClient

DEFAULT_REQUEST_TIMEOUT_MS = 5000
DEFAULT_POLL_INTERVAL_SECONDS = 30
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_TO_INDEX = {day: idx for idx, day in enumerate(WEEKDAYS)}
DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class ConfigError(Exception):
    """Raised when local config or policy is invalid."""


@dataclass(frozen=True)
class Config:
    technitium_base_url: str
    technitium_api_token: str
    request_timeout_ms: int = DEFAULT_REQUEST_TIMEOUT_MS
    poll_interval_seconds: int = DEFAULT_POLL_INTERVAL_SECONDS
    log_path: str | None = None
    domains_block_file_path: str = "domains_block.txt"


@dataclass(frozen=True)
class ScheduleWindow:
    days: frozenset[int]
    start: dt.time
    end: dt.time


@dataclass(frozen=True)
class Policy:
    schedule: ScheduleWindow
    client_ips: tuple[str, ...]
    universe_client_ips: tuple[str, ...]
    domains: tuple[str, ...]


@dataclass(frozen=True)
class DesiredState:
    active: bool
    bypass_ips: tuple[str, ...]
    domains: tuple[str, ...]


@dataclass(frozen=True)
class ReconcileResult:
    changed: bool
    bypass_updated: bool
    domains_updated: bool
    reload_attempted: bool
    reload_ok: bool
    blocking_enabled_corrected: bool


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"missing file: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read file {path}: {exc}") from exc

    if yaml is not None:
        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    else:
        # JSON is valid YAML; this fallback keeps the module testable offline.
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"PyYAML is not installed and {path} is not valid JSON; install PyYAML"
            ) from exc

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a top-level mapping")
    return data


def _check_file_mode(path: Path, expected_mode: int) -> None:
    try:
        actual_mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError as exc:
        raise ConfigError(f"missing file: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot stat file {path}: {exc}") from exc

    if actual_mode != expected_mode:
        raise ConfigError(
            f"{path} must have mode {oct(expected_mode)} but has {oct(actual_mode)}"
        )


def _require_str(data: dict[str, Any], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{path}: '{key}' must be a non-empty string")
    return value.strip()


def _optional_int(data: dict[str, Any], key: str, default: int, path: Path) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{path}: '{key}' must be a positive integer")
    return value


def _normalize_ipv4_list(
    values: Any,
    field_name: str,
    path: Path,
    allow_cidr: bool = False,
) -> tuple[str, ...]:
    if not isinstance(values, list):
        raise ConfigError(f"{path}: '{field_name}' must be an array of IPv4 strings")

    seen: set[str] = set()
    normalized: list[str] = []
    for item in values:
        if not isinstance(item, str):
            raise ConfigError(f"{path}: '{field_name}' entries must be strings")
        token = item.strip()
        if "/" in token:
            if not allow_cidr:
                raise ConfigError(
                    f"{path}: '{field_name}' does not allow CIDR entry '{item}'"
                )

            try:
                network = ipaddress.ip_network(token, strict=False)
            except ValueError as exc:
                raise ConfigError(
                    f"{path}: '{field_name}' has invalid CIDR '{item}'"
                ) from exc

            if not isinstance(network, ipaddress.IPv4Network):
                raise ConfigError(
                    f"{path}: '{field_name}' must contain IPv4 values, got '{item}'"
                )

            # For typical LAN subnets, skip network/broadcast addresses.
            ips_iter = network if network.prefixlen >= 31 else network.hosts()
            for ip in ips_iter:
                text = str(ip)
                if text not in seen:
                    seen.add(text)
                    normalized.append(text)
        else:
            try:
                ip = ipaddress.IPv4Address(token)
            except ipaddress.AddressValueError as exc:
                raise ConfigError(
                    f"{path}: '{field_name}' has invalid IPv4 '{item}'"
                ) from exc
            text = str(ip)
            if text not in seen:
                seen.add(text)
                normalized.append(text)

    return tuple(sorted(normalized, key=lambda ip: int(ipaddress.IPv4Address(ip))))


def _is_valid_domain(domain: str) -> bool:
    if len(domain) > 253 or "." not in domain:
        return False

    labels = domain.split(".")
    if any(not DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return False

    if labels[-1].isdigit():
        return False

    return True


def _normalize_domain_list(values: Any, path: Path) -> tuple[str, ...]:
    if not isinstance(values, list):
        raise ConfigError(f"{path}: 'domains' must be an array of domain strings")

    seen: set[str] = set()
    normalized: list[str] = []

    for item in values:
        if not isinstance(item, str):
            raise ConfigError(f"{path}: 'domains' entries must be strings")
        token = item.strip().lower().rstrip(".")
        if not token:
            raise ConfigError(f"{path}: domain entry cannot be empty")
        if not _is_valid_domain(token):
            raise ConfigError(f"{path}: invalid domain '{item}'")
        if token not in seen:
            seen.add(token)
            normalized.append(token)

    return tuple(sorted(normalized))


def _parse_hhmm(value: Any, field_name: str, path: Path) -> dt.time:
    if not isinstance(value, str):
        raise ConfigError(f"{path}: schedule '{field_name}' must be HH:MM string")

    match = re.fullmatch(r"(\d{2}):(\d{2})", value)
    if not match:
        raise ConfigError(f"{path}: schedule '{field_name}' must be HH:MM (24h)")

    hour = int(match.group(1))
    minute = int(match.group(2))
    if hour > 23 or minute > 59:
        raise ConfigError(f"{path}: schedule '{field_name}' has invalid time '{value}'")

    return dt.time(hour=hour, minute=minute)


def load_config(config_path: str) -> Config:
    path = Path(config_path)
    _check_file_mode(path, 0o600)
    data = _load_yaml(path)

    technitium_base_url = _require_str(data, "technitium_base_url", path).rstrip("/")
    technitium_api_token = _require_str(data, "technitium_api_token", path)
    domains_block_file_path = _require_str(data, "domains_block_file_path", path)

    request_timeout_ms = _optional_int(
        data, "request_timeout_ms", DEFAULT_REQUEST_TIMEOUT_MS, path
    )
    poll_interval_seconds = _optional_int(
        data, "poll_interval_seconds", DEFAULT_POLL_INTERVAL_SECONDS, path
    )

    log_path_raw = data.get("log_path")
    if log_path_raw is None:
        log_path = None
    elif isinstance(log_path_raw, str) and log_path_raw.strip():
        log_path = log_path_raw.strip()
    else:
        raise ConfigError(f"{path}: 'log_path' must be a non-empty string when set")

    return Config(
        technitium_base_url=technitium_base_url,
        technitium_api_token=technitium_api_token,
        request_timeout_ms=request_timeout_ms,
        poll_interval_seconds=poll_interval_seconds,
        log_path=log_path,
        domains_block_file_path=domains_block_file_path,
    )


def load_policy(policy_path: str) -> Policy:
    path = Path(policy_path)
    _check_file_mode(path, 0o644)
    data = _load_yaml(path)

    schedule = data.get("schedule")
    if not isinstance(schedule, dict):
        raise ConfigError(f"{path}: 'schedule' must be a mapping")

    days = schedule.get("days")
    if not isinstance(days, list) or not days:
        raise ConfigError(f"{path}: schedule.days must be a non-empty array")

    day_indexes: set[int] = set()
    for day in days:
        if not isinstance(day, str):
            raise ConfigError(f"{path}: schedule.days entries must be strings")
        normalized = day.strip().lower()
        if normalized not in DAY_TO_INDEX:
            raise ConfigError(f"{path}: invalid schedule day '{day}'")
        day_indexes.add(DAY_TO_INDEX[normalized])

    start = _parse_hhmm(schedule.get("start"), "start", path)
    end = _parse_hhmm(schedule.get("end"), "end", path)
    if start == end:
        raise ConfigError(f"{path}: schedule start and end cannot be equal")

    client_ips = _normalize_ipv4_list(
        data.get("client_ips"), "client_ips", path, allow_cidr=True
    )
    universe_client_ips = _normalize_ipv4_list(
        data.get("universe_client_ips"),
        "universe_client_ips",
        path,
        allow_cidr=True,
    )
    if not set(client_ips).issubset(universe_client_ips):
        raise ConfigError(f"{path}: client_ips must be a subset of universe_client_ips")

    domains = _normalize_domain_list(data.get("domains"), path)

    return Policy(
        schedule=ScheduleWindow(days=frozenset(day_indexes), start=start, end=end),
        client_ips=client_ips,
        universe_client_ips=universe_client_ips,
        domains=domains,
    )


def is_schedule_active(window: ScheduleWindow, now: dt.datetime) -> bool:
    today = now.weekday()
    now_time = now.time().replace(second=0, microsecond=0)

    if window.start < window.end:
        return (
            today in window.days
            and window.start <= now_time
            and now_time < window.end
        )

    yesterday = (today - 1) % 7
    return (today in window.days and now_time >= window.start) or (
        yesterday in window.days and now_time < window.end
    )


def compute_desired_state(policy: Policy, now: dt.datetime) -> DesiredState:
    active = is_schedule_active(policy.schedule, now)
    if active:
        blocked_clients = set(policy.client_ips)
        bypass = tuple(
            ip for ip in policy.universe_client_ips if ip not in blocked_clients
        )
    else:
        bypass = policy.universe_client_ips

    return DesiredState(active=active, bypass_ips=bypass, domains=policy.domains)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _write_text_if_changed(path: Path, content: str) -> bool:
    if _read_text(path) == content:
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def _render_domains(domains: tuple[str, ...]) -> str:
    if not domains:
        return ""
    return "\n".join(domains) + "\n"


def reconcile(
    client: TechnitiumClient,
    desired: DesiredState,
    domains_file_path: str,
    logger: logging.Logger,
) -> ReconcileResult:
    current_bypass, enable_blocking = client.get_blocking_state()

    bypass_updated = False
    blocking_enabled_corrected = False
    if current_bypass != desired.bypass_ips or not enable_blocking:
        client.set_blocking_bypass_list(desired.bypass_ips)
        bypass_updated = current_bypass != desired.bypass_ips
        blocking_enabled_corrected = not enable_blocking

    domains_content = _render_domains(desired.domains)
    domains_updated = _write_text_if_changed(Path(domains_file_path), domains_content)

    reload_attempted = False
    reload_ok = False
    if domains_updated:
        reload_attempted = True
        try:
            client.reload_block_lists_if_supported()
            reload_ok = True
        except ApiError as exc:
            logger.warning(
                "block list reload API unavailable/failed; relying on Technitium scheduled updates: %s",
                exc,
            )

    changed = (
        bypass_updated
        or domains_updated
        or blocking_enabled_corrected
    )

    if changed:
        logger.info(
            "applied change state=%s bypass_ip_count=%d domain_count=%d "
            "bypass_api=%s reload_api=%s",
            "ACTIVE" if desired.active else "INACTIVE",
            len(desired.bypass_ips),
            len(desired.domains),
            "success" if (bypass_updated or blocking_enabled_corrected) else "not-needed",
            (
                "success"
                if reload_attempted and reload_ok
                else "failed"
                if reload_attempted and not reload_ok
                else "not-needed"
            ),
        )

    return ReconcileResult(
        changed=changed,
        bypass_updated=bypass_updated,
        domains_updated=domains_updated,
        reload_attempted=reload_attempted,
        reload_ok=reload_ok,
        blocking_enabled_corrected=blocking_enabled_corrected,
    )


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("dns-block-scheduler")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


def _set_log_destination(logger: logging.Logger, log_path: str | None) -> None:
    current = getattr(logger, "_current_log_path", None)
    if current == log_path:
        return

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    if log_path:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    else:
        handler = logging.StreamHandler(sys.stdout)

    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    setattr(logger, "_current_log_path", log_path)


def run_cycle(
    config_path: str,
    policy_path: str,
    logger: logging.Logger,
    now: dt.datetime | None = None,
) -> tuple[Config, DesiredState, ReconcileResult]:
    config = load_config(config_path)
    _set_log_destination(logger, config.log_path)

    policy = load_policy(policy_path)
    desired = compute_desired_state(policy, now or dt.datetime.now())

    client = TechnitiumClient(
        base_url=config.technitium_base_url,
        token=config.technitium_api_token,
        timeout_ms=config.request_timeout_ms,
    )
    result = reconcile(
        client=client,
        desired=desired,
        domains_file_path=config.domains_block_file_path,
        logger=logger,
    )
    return config, desired, result


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scheduled DNS blocking for Technitium")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--policy", default="policy.yaml", help="Path to policy.yaml")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one reconcile cycle and exit",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv or sys.argv[1:])
    logger = _build_logger()

    sleep_seconds = DEFAULT_POLL_INTERVAL_SECONDS
    exit_code = 0

    while True:
        try:
            config, desired, result = run_cycle(args.config, args.policy, logger)
            sleep_seconds = config.poll_interval_seconds

            if not result.changed:
                logger.info(
                    "no change state=%s bypass_ip_count=%d domain_count=%d",
                    "ACTIVE" if desired.active else "INACTIVE",
                    len(desired.bypass_ips),
                    len(desired.domains),
                )

        except ConfigError as exc:
            logger.error("configuration error: %s", exc)
            exit_code = 1
        except ApiError as exc:
            logger.error("technitium API error: %s", exc)
            exit_code = 1
        except Exception:
            logger.exception("unexpected runtime error")
            exit_code = 1

        if args.once:
            return exit_code

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
