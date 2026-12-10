"""Config for seren-observatory.

Follows the SerenMemory convention (Memory leads, the rest follow) so a buddy
who set up one service already knows how to set up this one:

    * network settings live under a ``server:`` block (host/port)
    * config resolves: --config  ->  $SEREN_AGENT_CONFIG  ->
      ~/seren-observatory/seren-observatory.yaml  ->  built-in defaults
    * the file is named seren-observatory.yaml

DELIBERATE EXCEPTION - the bearer token is NOT here. Unlike SerenMemory, the
observatory's token is a SAFETY INTERLOCK, not a config knob: this plane can restart
services and trigger a sudoers-backed reboot, so the token lives in a secrets
file (default ~/.seren/secrets.json, chmod 600, written by the installer's
--gen-token) and is loaded by auth.load_token(). The observatory fails CLOSED on mutating methods when no token
exists. Putting the token in a yaml field would add a second, lower-security
path (yaml may be 644, may be committed) next to the deliberate secrets.json
one - a security regression dressed as consistency. Follow-the-leader on
STRUCTURE (--config, server: block, resolution order); NOT on collapsing auth
into config. (Observatory is the one service that binds the LAN by default; every sibling
is loopback since seren-meninges 2.3.0, and this file says 0.0.0.0 on purpose.)

What the yaml MAY carry is the secrets file's LOCATION - ``server.secrets_path``.
A path is not a secret, and per-install roots (~/seren/<install>/...) need it:
two clusters on one host must not share one ~/.seren/secrets.json. The env var
$SEREN_OBSERVATORY_SECRETS beats it; auth.resolve_secrets_path owns that order.

The services roster's location is config for the same reason -
``server.manifests_dir`` (default ~/.seren/services), beaten by
$SEREN_OBSERVATORY_MANIFESTS; manifests.resolve_manifests_dir owns that order.
Two installs on one host must not list and restart each other's services.
(~/.seren/services is still read alongside a moved roster, as the box's own -
the node's GPU daemons live there. See manifests.rosters.)
node.json is not movable: it describes the box, not an install.

And so is the install ledger's - ``server.installed_dir`` (default
~/.seren/installed), beaten by $SEREN_INSTALLED_DIR; upgrades.ledger_dirs owns
that order. The ledger is in the profile of whoever ran the installer, and a
service running as LocalSystem has another ~: it found no records there and
called every service "not upgradable" (9 Dec 2026).

Precedence (highest wins):
    1. Env vars  (AGENT_HOST/AGENT_PORT, and the SEREN_AGENT_* aliases;
                  SEREN_OBSERVATORY_SECRETS for the secrets path, applied at
                  resolve time by auth.resolve_secrets_path;
                  SEREN_OBSERVATORY_MANIFESTS for the roster, applied at
                  resolve time by manifests.resolve_manifests_dir)
    2. YAML file (operator's standing config)
    3. Defaults  (0.0.0.0:7777 - the Seren cluster convention)

Lenient parse (Postel-as-kindness): missing file or malformed YAML -> log and
fall back to defaults; a bad single value -> that key falls back, others apply.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Union

from pydantic import BaseModel, Field

try:
    import yaml  # type: ignore[import-untyped]
    _HAS_YAML = True
except ImportError:  # pragma: no cover - pyyaml is a hard dep, but be lenient
    _HAS_YAML = False


class TlsConfig(BaseModel):
    """Outbound TLS. ``trust_system_store: true`` verifies against the OS trust
    store (a box behind a proxy with a root of its own), through the ``corp``
    extra's truststore. pip does this by itself; this is for what the
    Observatory fetches: models, and whatever else goes out from here."""
    trust_system_store: bool = False


class UpdatesConfig(BaseModel):
    """\"Is there a newer seren-observatory\" checking. Cosmetic, opt-outable.

    Core in seren-meninges (2.x) and on by default; ``updates.enabled: false``
    in the yaml or SEREN_AGENT_UPDATES_ENABLED=false turns it off. A checker
    that could not look reports status="unavailable" rather than silently
    reading as "you're current" - see seren_meninges/updates.py for why that
    distinction is load-bearing.
    """
    enabled: bool = True
    check_interval_hours: float = 6.0
    index_url: str = "https://pypi.org/pypi/{distribution}/json"
    allow_prerelease: bool = False


class RippleConfig(BaseModel):
    """This box receives a ripple: POST /api/v1/system/ripple runs `command`
    AS `run_as` - the model that lives here, woken by a hippocampus on another
    node (seren_observatory.ripple has the why). Off until enabled; the caller
    sends only the message, never the command."""
    enabled: bool = False
    command: Union[list[str], str] = Field(default_factory=lambda: ["claude", "-p", "{message}"])
    # Whose account the command runs as (seren_sinew.runas). Blank = the
    # Observatory's own, refused when that is root or LocalSystem. The
    # Starwright card fills it with whoever installed it.
    run_as: str = ""
    cwd: str = ""
    timeout_seconds: int = 900
    # true: the message goes on the command's stdin instead of {message} - for
    # `ssh host claude -p`, where a remote shell would re-parse an argument.
    stdin: bool = False


class CarabinersConfig(BaseModel):
    """The carabiners clipped on this box, for Lodestar's Rack: every
    <name>.kbh in `folder` with its <name>.yaml beside it, read and changed
    by running the .kbh AS `run_as` (seren_sinew.carabiners has the why).
    Off until enabled; a caller names a carabiner, never a path or a
    command."""
    enabled: bool = False
    folder: str = ""
    # What runs the .kbh. Blank = this Observatory's own python.
    python: str = ""
    # Whose account it runs as. Blank = ripple.run_as, the person the model on
    # this box belongs to; the yaml is theirs, and a root service must not
    # write it as itself.
    run_as: str = ""
    timeout_seconds: int = 60
    # An upgrade belays before and after the swap; each belay waits on every
    # service the yaml names.
    upgrade_timeout_seconds: int = 600


class ObservatoryConfig(BaseModel):
    """seren-observatory network config. Defaults match the cluster convention:
    bind all interfaces (trusted LAN) on 7777.

    NOTE: no token field here, on purpose - see module docstring.
    """

    # Bind all interfaces by default - the observatory is a cluster plane meant to be
    # reached from Lodestar across the trusted LAN. (Contrast Margin,
    # which is private and binds 127.0.0.1.) The auth interlock, not the bind
    # address, is what protects the mutating endpoints.
    host: str = "0.0.0.0"
    port: int = 7777
    # WHERE the token file is - never the token. Kept as the raw string (~
    # unexpanded) so it reads back as the operator wrote it; expansion and the
    # env override happen in auth.resolve_secrets_path, at call time.
    secrets_path: str = "~/.seren/secrets.json"
    # WHERE the services/*.json roster is. Raw string for the same reason;
    # the env override and expansion happen in manifests.resolve_manifests_dir.
    manifests_dir: str = "~/.seren/services"
    # WHERE the installers' records are (<service>.json: the package, its venv).
    # Raw string; upgrades.ledger_dirs has the env override and the expansion.
    installed_dir: str = "~/.seren/installed"
    tls: TlsConfig = Field(default_factory=TlsConfig)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    ripple: RippleConfig = Field(default_factory=RippleConfig)
    carabiners: CarabinersConfig = Field(default_factory=CarabinersConfig)


_DEFAULT_CONFIG_PATH = Path.home() / "seren-observatory" / "seren-observatory.yaml"


def _resolve_config_path(explicit_path: Optional[str] = None) -> Optional[Path]:
    """--config -> $SEREN_AGENT_CONFIG -> ~/seren-observatory/seren-observatory.yaml -> None."""
    if explicit_path:
        return Path(explicit_path).expanduser()
    env = os.getenv("SEREN_AGENT_CONFIG")
    if env:
        return Path(env).expanduser()
    if _DEFAULT_CONFIG_PATH.exists():
        return _DEFAULT_CONFIG_PATH
    return None


def _load_yaml_lenient(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if not _HAS_YAML:
        print(f"[seren-observatory] config: pyyaml not installed; ignoring {path}")
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:
        print(f"[seren-observatory] config: failed to parse {path}: {e} (using defaults)")
        return {}
    if data is None:
        return {}
    if not isinstance(data, dict):
        print(f"[seren-observatory] config: {path} top-level must be a mapping; got "
              f"{type(data).__name__} (using defaults)")
        return {}
    return data


def _apply_server_overrides(cfg: ObservatoryConfig, server: dict[str, Any], *, source: str) -> None:
    """Apply per-key overrides; each key try/except'd so one bad value doesn't
    sink the others. Only host/port/secrets_path/manifests_dir/installed_dir are known -
    anything else is ignored with a note (notably 'bearer_token', which is
    intentionally NOT honored here)."""
    known = {"host", "port", "secrets_path", "manifests_dir", "installed_dir"}
    saw_token = False
    for key, raw in server.items():
        if key == "bearer_token":
            saw_token = True
            continue
        if key not in known:
            print(f"[seren-observatory] config: ignoring unknown server key '{key}' from {source}")
            continue
        try:
            current = cfg.model_dump()
            current[key] = raw
            cfg.__dict__.update(ObservatoryConfig.model_validate(current).__dict__)
        except Exception as e:
            print(f"[seren-observatory] config: ignored bad value for '{key}' from {source}: {e}")
    if saw_token:
        # Loud, specific note: the token is not a config field by design.
        # Printed AFTER the loop so it names the secrets file this yaml
        # actually resolves to, even when secrets_path comes after the token.
        from .auth import resolve_secrets_path
        print("[seren-observatory] config: 'bearer_token' in the yaml is ignored "
              "by design - the observatory token lives in "
              f"{resolve_secrets_path(cfg.secrets_path)} "
              "(the installer's --gen-token writes it). See config.py for why.")


def _apply_block(cfg: ObservatoryConfig, block: str, values: dict[str, Any], *, source: str) -> None:
    """A nested block (updates:, ripple:), per key like the server: block: a bad
    value falls back with a note, an unknown key is named. The updates: block
    went unread for a while - Starwright's --no-updates wrote
    ``updates: enabled: false`` and only the env var switched the check off."""
    model = type(getattr(cfg, block))
    known = set(model.model_fields)
    for key, raw in values.items():
        if key not in known:
            print(f"[seren-observatory] config: ignoring unknown {block} key '{key}' from {source}")
            continue
        try:
            current = getattr(cfg, block).model_dump()
            current[key] = raw
            setattr(cfg, block, model.model_validate(current))
        except Exception as e:
            print(f"[seren-observatory] config: ignored bad value for '{block}.{key}' from {source}: {e}")


def load_config(path: Optional[str] = None) -> ObservatoryConfig:
    """Defaults -> YAML (server:, updates: and ripple: blocks) -> env vars. Never raises on bad input.

    ``path`` is the --config flag value (highest-priority config location).
    """
    cfg = ObservatoryConfig()

    # Layer 2: YAML
    yaml_path = _resolve_config_path(path)
    if yaml_path is not None:
        data = _load_yaml_lenient(yaml_path)
        server = data.get("server")
        if isinstance(server, dict):
            _apply_server_overrides(cfg, server, source=str(yaml_path))
        elif server is not None:
            print(f"[seren-observatory] config: 'server' in {yaml_path} must be a mapping; ignoring")
        for block in ("tls", "updates", "ripple", "carabiners"):
            values = data.get(block)
            if isinstance(values, dict):
                _apply_block(cfg, block, values, source=str(yaml_path))
            elif values is not None:
                print(f"[seren-observatory] config: '{block}' in {yaml_path} must be a mapping; ignoring")

    # Layer 3: env vars (highest precedence). Honor BOTH the original
    # AGENT_HOST/AGENT_PORT (what app.py historically read, and what the old
    # launcher exported) AND the SEREN_AGENT_* aliases the yaml sample
    # documents. The SEREN_AGENT_* form wins if both are somehow set, since
    # it's the documented, namespaced one.
    env_overrides: dict[str, Any] = {}
    for env_key, attr in (("AGENT_HOST", "host"),
                          ("AGENT_PORT", "port"),
                          ("SEREN_AGENT_HOST", "host"),
                          ("SEREN_AGENT_PORT", "port")):
        v = os.getenv(env_key)
        if v is not None:
            env_overrides[attr] = v
    if env_overrides:
        _apply_server_overrides(cfg, env_overrides, source="environment")

    # Update checking is cosmetic, so it gets a deploy-time off switch that
    # needs no config file - handy for a systemd unit or a locked-down box
    # that must not make outbound calls.
    if (v := os.getenv("SEREN_AGENT_UPDATES_ENABLED")) is not None:
        cfg.updates.enabled = v.strip().lower() in ("1", "true", "yes", "on")
    return cfg


def trust_system_store(cfg: ObservatoryConfig) -> bool:
    """tls.trust_system_store, done: before the app is built, so before
    anything opens a connection. True when it took; on without the package is
    said and carried on from."""
    if not cfg.tls.trust_system_store:
        return False
    try:
        import truststore
    except ImportError:
        print("[seren-observatory] tls.trust_system_store is on but 'truststore' is not installed: "
              "pip install 'seren-observatory[corp]' (continuing with certifi)")
        return False
    truststore.inject_into_ssl()
    print("[seren-observatory] TLS: using the OS trust store")
    return True
