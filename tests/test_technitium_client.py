import json

import pytest

from client import (
    ApiError,
    TechnitiumClient,
    _normalize_bypass_value,
    _compact_ipv4_entries,
    load_technitium_connection_config,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"status": "ok", "response": {}}
        self.text = text

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": params,
                "json": json,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("No fake responses left")
        return self.responses.pop(0)


def test_load_connection_config_reads_minimal_schema(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        json.dumps(
            {
                "technitium_base_url": "http://localhost:5380/",
                "technitium_api_token": "secret",
                "request_timeout_ms": 9000,
                "extra": "ignored",
            }
        ),
        encoding="utf-8",
    )
    config_path.chmod(0o600)

    connection = load_technitium_connection_config(str(config_path))

    assert connection.base_url == "http://localhost:5380"
    assert connection.token == "secret"
    assert connection.timeout_ms == 9000


def test_load_connection_config_enforces_mode_0600(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        json.dumps(
            {
                "technitium_base_url": "http://localhost:5380",
                "technitium_api_token": "secret",
            }
        ),
        encoding="utf-8",
    )
    config_path.chmod(0o644)

    with pytest.raises(ValueError):
        load_technitium_connection_config(str(config_path))


def test_get_blocking_state_parses_settings():
    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "status": "ok",
                    "response": {
                        "blockingBypassList": ["192.168.1.20", "192.168.1.2"],
                        "enableBlocking": True,
                    },
                }
            )
        ]
    )
    client = TechnitiumClient("http://localhost:5380", "secret", 5000, session=session)

    bypass, enabled = client.get_blocking_state()

    assert bypass == ("192.168.1.2", "192.168.1.20")
    assert enabled
    assert session.calls[0]["params"]["token"] == "secret"


def test_set_and_reload_endpoints():
    session = FakeSession(
        [
            FakeResponse(payload={"status": "ok", "response": {}}),
            FakeResponse(payload={"status": "ok", "response": {}}),
        ]
    )
    client = TechnitiumClient("http://localhost:5380", "secret", 5000, session=session)

    client.set_blocking_bypass_list(("192.168.1.2",))
    client.reload_block_lists_if_supported()

    assert session.calls[0]["method"] == "POST"
    assert session.calls[0]["url"].endswith("/api/settings/set")
    assert session.calls[0]["json"] == {
        "enableBlocking": True,
        "blockingBypassList": ["192.168.1.2"],
    }

    assert session.calls[1]["method"] == "POST"
    assert session.calls[1]["url"].endswith("/api/settings/forceUpdateBlockLists")


def test_set_bypass_compacts_payload_entries():
    session = FakeSession([FakeResponse(payload={"status": "ok", "response": {}})])
    client = TechnitiumClient("http://localhost:5380", "secret", 5000, session=session)

    client.set_blocking_bypass_list(("192.168.1.2", "192.168.1.3"))

    assert session.calls[0]["json"] == {
        "enableBlocking": True,
        "blockingBypassList": ["192.168.1.2/31"],
    }


def test_set_bypass_raises_when_compacted_entries_still_exceed_limit():
    session = FakeSession([])
    client = TechnitiumClient("http://localhost:5380", "secret", 5000, session=session)
    bypass_ips = tuple(f"10.0.{idx}.1" for idx in range(256))

    with pytest.raises(ApiError, match="exceeds Technitium limit"):
        client.set_blocking_bypass_list(bypass_ips)


def test_http_error_raises_api_error():
    session = FakeSession([FakeResponse(status_code=500, text="oops")])
    client = TechnitiumClient("http://localhost:5380", "secret", 5000, session=session)

    with pytest.raises(ApiError):
        client.get_blocking_state()


def test_normalize_bypass_value_parses_comma_string():
    bypass = _normalize_bypass_value("192.168.1.20, 192.168.1.2")
    assert bypass == ("192.168.1.2", "192.168.1.20")


def test_normalize_bypass_value_expands_cidr():
    bypass = _normalize_bypass_value("192.168.1.0/30")
    assert bypass == ("192.168.1.1", "192.168.1.2")


def test_compact_ipv4_entries_supports_mixed_output():
    entries = _compact_ipv4_entries(("192.168.1.1", "192.168.1.2", "192.168.1.3"))
    assert entries == ["192.168.1.1", "192.168.1.2/31"]
