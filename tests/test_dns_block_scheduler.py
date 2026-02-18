import datetime as dt
import json

import pytest

from dns_block_scheduler import (
    ConfigError,
    DesiredState,
    Policy,
    ScheduleWindow,
    compute_desired_state,
    is_schedule_active,
    load_config,
    load_policy,
    reconcile,
)
from technitium_client import ApiError


class FakeClient:
    def __init__(self, bypass, enable_blocking=True, reload_error=None):
        self.bypass = tuple(bypass)
        self.enable_blocking = enable_blocking
        self.reload_error = reload_error
        self.set_calls = []
        self.reload_calls = 0

    def get_blocking_state(self):
        return self.bypass, self.enable_blocking

    def set_blocking_bypass_list(self, bypass_ips):
        self.set_calls.append(tuple(bypass_ips))
        self.bypass = tuple(bypass_ips)
        self.enable_blocking = True

    def reload_block_lists_if_supported(self):
        self.reload_calls += 1
        if self.reload_error:
            raise self.reload_error


class DummyLogger:
    def __init__(self):
        self.messages = []

    def info(self, msg, *args):
        self.messages.append(("info", msg % args if args else msg))

    def warning(self, msg, *args):
        self.messages.append(("warning", msg % args if args else msg))


def test_same_day_window_boundaries():
    window = ScheduleWindow(days=frozenset({0}), start=dt.time(15, 0), end=dt.time(17, 0))

    assert not is_schedule_active(window, dt.datetime(2026, 2, 23, 14, 59))
    assert is_schedule_active(window, dt.datetime(2026, 2, 23, 15, 0))
    assert is_schedule_active(window, dt.datetime(2026, 2, 23, 16, 59))
    assert not is_schedule_active(window, dt.datetime(2026, 2, 23, 17, 0))


def test_overnight_window_boundaries():
    window = ScheduleWindow(days=frozenset({0}), start=dt.time(22, 0), end=dt.time(6, 0))

    assert is_schedule_active(window, dt.datetime(2026, 2, 23, 23, 0))
    assert is_schedule_active(window, dt.datetime(2026, 2, 24, 5, 59))
    assert not is_schedule_active(window, dt.datetime(2026, 2, 24, 6, 0))
    assert not is_schedule_active(window, dt.datetime(2026, 2, 22, 5, 0))


def test_config_mode_mismatch(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        json.dumps(
            {
                "technitium_base_url": "http://127.0.0.1:5380",
                "technitium_api_token": "token",
                "domains_block_file_path": "/tmp/domains.txt",
            }
        ),
        encoding="utf-8",
    )
    config_path.chmod(0o644)

    with pytest.raises(ConfigError):
        load_config(str(config_path))


def test_policy_mode_mismatch(tmp_path):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        json.dumps(
            {
                "schedule": {"days": ["mon"], "start": "09:00", "end": "10:00"},
                "client_ips": ["192.168.1.2"],
                "universe_client_ips": ["192.168.1.2"],
                "domains": ["example.com"],
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o600)

    with pytest.raises(ConfigError):
        load_policy(str(policy_path))


def test_invalid_policy_values(tmp_path):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        json.dumps(
            {
                "schedule": {
                    "days": ["monday"],
                    "start": "09:00",
                    "end": "09:00",
                },
                "client_ips": ["bad-ip"],
                "universe_client_ips": ["192.168.1.2"],
                "domains": ["bad_domain"],
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o644)

    with pytest.raises(ConfigError):
        load_policy(str(policy_path))


def test_client_ips_must_be_subset(tmp_path):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        json.dumps(
            {
                "schedule": {"days": ["mon"], "start": "09:00", "end": "10:00"},
                "client_ips": ["192.168.1.5"],
                "universe_client_ips": ["192.168.1.2"],
                "domains": ["example.com"],
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o644)

    with pytest.raises(ConfigError):
        load_policy(str(policy_path))


def test_policy_cidr_expansion(tmp_path):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        json.dumps(
            {
                "schedule": {"days": ["mon"], "start": "09:00", "end": "10:00"},
                "client_ips": ["192.168.1.2", "192.168.20.64/30"],
                "universe_client_ips": ["192.168.1.0/30", "192.168.20.64/30"],
                "domains": ["example.com"],
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o644)

    policy = load_policy(str(policy_path))

    assert policy.client_ips == (
        "192.168.1.2",
        "192.168.20.65",
        "192.168.20.66",
    )
    assert policy.universe_client_ips == (
        "192.168.1.1",
        "192.168.1.2",
        "192.168.20.65",
        "192.168.20.66",
    )


def test_policy_rejects_invalid_cidr(tmp_path):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(
        json.dumps(
            {
                "schedule": {"days": ["mon"], "start": "09:00", "end": "10:00"},
                "client_ips": ["192.168.1.0/33"],
                "universe_client_ips": ["192.168.1.0/24"],
                "domains": ["example.com"],
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o644)

    with pytest.raises(ConfigError):
        load_policy(str(policy_path))


def test_active_and_inactive_bypass_sets():
    policy = Policy(
        schedule=ScheduleWindow(days=frozenset({0}), start=dt.time(15, 0), end=dt.time(16, 0)),
        client_ips=("192.168.1.20", "192.168.1.30"),
        universe_client_ips=("192.168.1.2", "192.168.1.20", "192.168.1.30"),
        domains=("example.com",),
    )

    active_state = compute_desired_state(policy, dt.datetime(2026, 2, 23, 15, 30))
    inactive_state = compute_desired_state(policy, dt.datetime(2026, 2, 23, 16, 30))

    assert active_state.active
    assert active_state.bypass_ips == ("192.168.1.2",)

    assert not inactive_state.active
    assert inactive_state.bypass_ips == ("192.168.1.2", "192.168.1.20", "192.168.1.30")


def test_noop_when_state_already_matches(tmp_path):
    domains_path = tmp_path / "domains.txt"
    domains_path.write_text("example.com\n", encoding="utf-8")
    client = FakeClient(("192.168.1.2",), enable_blocking=True)
    logger = DummyLogger()
    desired = DesiredState(
        active=True,
        bypass_ips=("192.168.1.2",),
        domains=("example.com",),
    )

    result = reconcile(client, desired, str(domains_path), logger)

    assert not result.changed
    assert client.set_calls == []
    assert client.reload_calls == 0


def test_updates_bypass_only(tmp_path):
    domains_path = tmp_path / "domains.txt"
    domains_path.write_text("example.com\n", encoding="utf-8")
    client = FakeClient(("192.168.1.50",), enable_blocking=True)
    logger = DummyLogger()
    desired = DesiredState(
        active=True,
        bypass_ips=("192.168.1.2",),
        domains=("example.com",),
    )

    result = reconcile(client, desired, str(domains_path), logger)

    assert result.changed
    assert result.bypass_updated
    assert not result.domains_updated
    assert client.set_calls == [("192.168.1.2",)]
    assert client.reload_calls == 0


def test_updates_domains_only(tmp_path):
    domains_path = tmp_path / "domains.txt"
    domains_path.write_text("old.com\n", encoding="utf-8")
    client = FakeClient(("192.168.1.2",), enable_blocking=True)
    logger = DummyLogger()
    desired = DesiredState(
        active=False,
        bypass_ips=("192.168.1.2",),
        domains=("example.com",),
    )

    result = reconcile(client, desired, str(domains_path), logger)

    assert result.changed
    assert not result.bypass_updated
    assert result.domains_updated
    assert client.set_calls == []
    assert client.reload_calls == 1
    assert domains_path.read_text(encoding="utf-8") == "example.com\n"


def test_updates_both_and_corrects_blocking_flag(tmp_path):
    domains_path = tmp_path / "domains.txt"
    domains_path.write_text("old.com\n", encoding="utf-8")
    client = FakeClient(("192.168.1.50",), enable_blocking=False)
    logger = DummyLogger()
    desired = DesiredState(
        active=True,
        bypass_ips=("192.168.1.2",),
        domains=("example.com",),
    )

    result = reconcile(client, desired, str(domains_path), logger)

    assert result.changed
    assert result.bypass_updated
    assert result.domains_updated
    assert result.blocking_enabled_corrected
    assert client.set_calls == [("192.168.1.2",)]
    assert client.reload_calls == 1


def test_reload_failure_is_warning_only(tmp_path):
    domains_path = tmp_path / "domains.txt"
    domains_path.write_text("old.com\n", encoding="utf-8")
    client = FakeClient(("192.168.1.2",), enable_blocking=True, reload_error=ApiError("404"))
    logger = DummyLogger()
    desired = DesiredState(
        active=False,
        bypass_ips=("192.168.1.2",),
        domains=("example.com",),
    )

    result = reconcile(client, desired, str(domains_path), logger)

    assert result.changed
    assert result.reload_attempted
    assert not result.reload_ok
    assert any(level == "warning" for level, _ in logger.messages)
