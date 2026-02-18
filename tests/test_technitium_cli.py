import json

import technitium_cli
from technitium_client import ApiError


def _write_config(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)


def test_health_success(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def get_settings(self):
            return {"ok": True}

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "health"])

    assert rc == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "ok": True,
        "base_url": "http://localhost:5380",
        "authenticated": True,
    }


def test_health_failure_outputs_error_and_base_url(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def get_settings(self):
            raise ApiError("bad auth")

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "health"])

    assert rc == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert output["base_url"] == "http://localhost:5380"
    assert "bad auth" in output["error"]


def test_get_state_json_output(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def get_blocking_state(self):
            return ("192.168.1.2", "192.168.1.20"), True

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "get-state"])

    assert rc == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "enable_blocking": True,
        "bypass_ips": ["192.168.1.2", "192.168.1.20"],
        "bypass_count": 2,
    }


def test_set_bypass_expands_cidr_and_sorts(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    calls = {}

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def set_blocking_bypass_list(self, bypass_ips):
            calls["bypass_ips"] = tuple(bypass_ips)

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(
        [
            "--config",
            str(config_path),
            "set-bypass",
            "--ip",
            "192.168.1.3",
            "--ip",
            "192.168.1.0/30",
            "--ip",
            "192.168.1.2",
        ]
    )

    assert rc == 0
    assert calls["bypass_ips"] == ("192.168.1.1", "192.168.1.2", "192.168.1.3")
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "applied": True,
        "bypass_ips": ["192.168.1.1", "192.168.1.2", "192.168.1.3"],
        "bypass_count": 3,
    }


def test_reload_blocklists_success(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def reload_block_lists_if_supported(self):
            return None

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "reload-blocklists"])

    assert rc == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {"reloaded": True}


def test_reload_blocklists_failure(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
            "technitium_api_token": "secret",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            self.base_url = base_url

        def reload_block_lists_if_supported(self):
            raise ApiError("reload failed")

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "reload-blocklists"])

    assert rc == 1
    output = json.loads(capsys.readouterr().out)
    assert "reload failed" in output["error"]


def test_config_and_flag_override_precedence(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://from-config:5380",
            "technitium_api_token": "config-token",
            "request_timeout_ms": 5000,
        },
    )

    init_args = {}

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            init_args["base_url"] = base_url
            init_args["token"] = token
            init_args["timeout_ms"] = timeout_ms
            self.base_url = base_url

        def get_blocking_state(self):
            return (), False

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(
        [
            "--config",
            str(config_path),
            "--base-url",
            "http://override:5380/",
            "--token",
            "override-token",
            "--timeout-ms",
            "12000",
            "get-state",
        ]
    )

    assert rc == 0
    assert init_args == {
        "base_url": "http://override:5380",
        "token": "override-token",
        "timeout_ms": 12000,
    }
    output = json.loads(capsys.readouterr().out)
    assert output["bypass_count"] == 0


def test_missing_required_fields_returns_exit_1(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.yaml"
    _write_config(
        config_path,
        {
            "technitium_base_url": "http://localhost:5380",
        },
    )

    class Client:
        def __init__(self, base_url, token, timeout_ms):
            raise AssertionError("client should not be constructed when config is invalid")

    monkeypatch.setattr(technitium_cli, "TechnitiumClient", Client)

    rc = technitium_cli.main(["--config", str(config_path), "get-state"])

    assert rc == 1
    output = json.loads(capsys.readouterr().out)
    assert "technitium_api_token" in output["error"]
