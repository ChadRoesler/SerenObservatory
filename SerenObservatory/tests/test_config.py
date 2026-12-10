"""Tests for seren_observatory.config.load_config().

Critically asserts that bearer_token in the yaml is IGNORED (the token is a
secrets.json safety interlock, not a config field).
"""
from __future__ import annotations

import pytest

from seren_observatory.config import ObservatoryConfig, load_config


@pytest.fixture
def cfg_path(tmp_path, monkeypatch):
    p = tmp_path / "seren-observatory.yaml"
    monkeypatch.setenv("SEREN_AGENT_CONFIG", str(p))
    for k in ("AGENT_HOST", "AGENT_PORT", "SEREN_AGENT_HOST", "SEREN_AGENT_PORT"):
        monkeypatch.delenv(k, raising=False)
    return p


def test_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("SEREN_AGENT_CONFIG", str(tmp_path / "nope.yaml"))
    for k in ("AGENT_HOST", "AGENT_PORT", "SEREN_AGENT_HOST", "SEREN_AGENT_PORT"):
        monkeypatch.delenv(k, raising=False)
    cfg = load_config()
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 7777


def test_yaml_server_block(cfg_path):
    cfg_path.write_text("server:\n  host: 127.0.0.1\n  port: 9999\n")
    cfg = load_config()
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 9999


def test_config_arg_resolves(tmp_path, monkeypatch):
    for k in ("AGENT_HOST", "AGENT_PORT", "SEREN_AGENT_HOST",
              "SEREN_AGENT_PORT", "SEREN_AGENT_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    explicit = tmp_path / "explicit.yaml"
    explicit.write_text("server:\n  port: 4242\n")
    cfg = load_config(str(explicit))
    assert cfg.port == 4242


def test_bearer_token_in_yaml_is_ignored(cfg_path, capsys):
    """THE load-bearing test: a token in the yaml must NOT become the observatory's
    auth token. It's ignored with a loud note; auth stays on secrets.json."""
    cfg_path.write_text(
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 7777\n"
        "  bearer_token: sneaky-token-that-should-be-ignored\n"
    )
    cfg = load_config()
    # cfg has no token attribute at all
    assert not hasattr(cfg, "bearer_token")
    assert not hasattr(cfg, "token")
    # and the value never leaks into host/port
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 7777
    captured = capsys.readouterr()
    assert "ignored by design" in (captured.out + captured.err)


def test_secrets_path_default(monkeypatch, tmp_path):
    monkeypatch.setenv("SEREN_AGENT_CONFIG", str(tmp_path / "nope.yaml"))
    assert load_config().secrets_path == "~/.seren/secrets.json"


def test_yaml_secrets_path(cfg_path):
    """The LOCATION of the secrets file is a config key; the token is not."""
    cfg_path.write_text("server:\n  secrets_path: ~/seren/alpha/secrets.json\n")
    cfg = load_config()
    assert cfg.secrets_path == "~/seren/alpha/secrets.json"


def test_bad_secrets_path_value_falls_back(cfg_path, capsys):
    cfg_path.write_text("server:\n  secrets_path: [not, a, path]\n  port: 8123\n")
    cfg = load_config()
    assert cfg.secrets_path == "~/.seren/secrets.json"
    assert cfg.port == 8123
    captured = capsys.readouterr()
    assert "ignored bad value for 'secrets_path'" in (captured.out + captured.err)


def test_manifests_dir_default(monkeypatch, tmp_path):
    monkeypatch.setenv("SEREN_AGENT_CONFIG", str(tmp_path / "nope.yaml"))
    assert load_config().manifests_dir == "~/.seren/services"


def test_yaml_manifests_dir(cfg_path):
    """Per-install roots point the roster at <root>/manifests."""
    cfg_path.write_text("server:\n  manifests_dir: ~/seren/alpha/manifests\n")
    cfg = load_config()
    assert cfg.manifests_dir == "~/seren/alpha/manifests"


def test_bad_manifests_dir_value_falls_back(cfg_path, capsys):
    cfg_path.write_text("server:\n  manifests_dir: [not, a, path]\n  port: 8123\n")
    cfg = load_config()
    assert cfg.manifests_dir == "~/.seren/services"
    assert cfg.port == 8123
    captured = capsys.readouterr()
    assert "ignored bad value for 'manifests_dir'" in (captured.out + captured.err)


def test_bearer_token_note_names_the_configured_secrets_file(cfg_path, capsys, tmp_path):
    """The 'token is ignored' note tells the operator where the token DOES
    go - that has to be the configured file, even if it's listed after the
    token in the yaml."""
    where = tmp_path / "alpha-secrets.json"
    cfg_path.write_text(
        "server:\n"
        "  bearer_token: nope\n"
        f"  secrets_path: '{where}'\n"
    )
    load_config()
    captured = capsys.readouterr()
    assert str(where) in (captured.out + captured.err)


def test_env_overrides_yaml(cfg_path, monkeypatch):
    cfg_path.write_text("server:\n  port: 9999\n")
    monkeypatch.setenv("AGENT_PORT", "5555")
    cfg = load_config()
    assert cfg.port == 5555


def test_seren_observatory_env_alias(cfg_path, monkeypatch):
    cfg_path.write_text("server:\n  port: 9999\n")
    monkeypatch.setenv("SEREN_AGENT_PORT", "6666")
    cfg = load_config()
    assert cfg.port == 6666


def test_malformed_yaml_falls_back(cfg_path, capsys):
    cfg_path.write_text("server:\n  port: [bad: yaml\n")
    cfg = load_config()
    assert cfg.port == 7777
    captured = capsys.readouterr()
    assert "failed to parse" in (captured.out + captured.err)


def test_bad_port_value_falls_back(cfg_path, capsys):
    cfg_path.write_text("server:\n  port: not-a-number\n  host: 10.0.0.5\n")
    cfg = load_config()
    assert cfg.port == 7777          # bad value falls back
    assert cfg.host == "10.0.0.5"    # good value applies
    captured = capsys.readouterr()
    assert "ignored bad value for 'port'" in (captured.out + captured.err)


def test_unknown_key_ignored(cfg_path, capsys):
    cfg_path.write_text("server:\n  port: 8888\n  enable_skynet: true\n")
    cfg = load_config()
    assert cfg.port == 8888
    captured = capsys.readouterr()
    assert "unknown server key 'enable_skynet'" in (captured.out + captured.err)


def test_default_host_is_cluster_bind():
    """Observatory follows the leader on structure but keeps its 0.0.0.0 cluster
    bind (it's a LAN plane; the auth interlock is the guard, not the bind)."""
    assert ObservatoryConfig().host == "0.0.0.0"


def test_yaml_updates_block_is_read(cfg_path, monkeypatch):
    """Starwright's --no-updates writes this block; it went unread and only the
    env var switched the check off."""
    monkeypatch.delenv("SEREN_AGENT_UPDATES_ENABLED", raising=False)
    cfg_path.write_text("updates:\n  enabled: false\n  check_interval_hours: 12\n")
    cfg = load_config()
    assert cfg.updates.enabled is False
    assert cfg.updates.check_interval_hours == 12


def test_updates_env_beats_yaml(cfg_path, monkeypatch):
    monkeypatch.setenv("SEREN_AGENT_UPDATES_ENABLED", "true")
    cfg_path.write_text("updates:\n  enabled: false\n")
    assert load_config().updates.enabled is True


def test_bad_updates_value_falls_back(cfg_path, monkeypatch, capsys):
    monkeypatch.delenv("SEREN_AGENT_UPDATES_ENABLED", raising=False)
    cfg_path.write_text("updates:\n  check_interval_hours: soon\n  enabled: false\n  phone_home: true\n")
    cfg = load_config()
    assert cfg.updates.check_interval_hours == 6.0   # bad value falls back
    assert cfg.updates.enabled is False              # good value applies
    out = capsys.readouterr().out
    assert "ignored bad value for 'updates.check_interval_hours'" in out
    assert "unknown updates key 'phone_home'" in out


# ── another account's ~ , and a proxy's root ─────────────────────────────────

def test_the_install_ledger_can_be_named_and_the_env_beats_it(cfg_path, fake_home, monkeypatch):
    """A LocalSystem service has SYSTEM's ~, and the records are in the
    installer's: every service read as not upgradable (9 Dec 2026)."""
    from seren_observatory import upgrades
    from seren_observatory.app import create_app
    monkeypatch.delenv("SEREN_INSTALLED_DIR", raising=False)
    theirs, env = fake_home / "person" / "installed", fake_home / "env"
    default = fake_home / ".seren" / "installed"
    cfg_path.write_text(f"server:\n  installed_dir: '{theirs}'\n")
    create_app(load_config())
    assert upgrades.ledger_dirs() == [theirs, default]
    monkeypatch.setenv("SEREN_INSTALLED_DIR", str(env))
    assert upgrades.ledger_dirs() == [env, theirs, default]
    cfg_path.write_text("server:\n  port: 7777\n")
    monkeypatch.delenv("SEREN_INSTALLED_DIR")
    create_app(load_config())
    assert upgrades.ledger_dirs() == [default], "the default is named once, and another app's setting does not linger"


def test_trust_system_store_is_off_until_asked_for_and_says_when_it_cannot(cfg_path, monkeypatch, capsys):
    import sys
    import types
    from seren_observatory.config import trust_system_store
    took = []
    monkeypatch.setitem(sys.modules, "truststore", types.SimpleNamespace(inject_into_ssl=lambda: took.append(1)))
    cfg_path.write_text("server:\n  port: 1\n")
    assert trust_system_store(load_config()) is False and took == []
    cfg_path.write_text("tls:\n  trust_system_store: true\n")
    assert trust_system_store(load_config()) is True and took == [1]
    monkeypatch.setitem(sys.modules, "truststore", None)            # not installed
    assert trust_system_store(load_config()) is False
    assert "seren-observatory[corp]" in capsys.readouterr().out
