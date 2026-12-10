"""Entry point for `python -m seren_observatory`.

Accepts --config / -c to match the SerenMemory convention (Memory leads, the
rest follow). Host/port come from the resolved config (which itself layers
defaults < yaml < env). The bearer token is NOT a config concern - it's loaded
separately from the secrets file (default ~/.seren/secrets.json; only its
location is configurable) by auth.load_token(). See config.py.
"""
from __future__ import annotations

import argparse

import uvicorn

from .app import create_app
from .config import load_config, trust_system_store


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="seren_observatory",
        description="seren-observatory - per-node management plane.")
    parser.add_argument(
        "--config", "-c", default=None,
        help="Path to seren-observatory.yaml (default: $SEREN_AGENT_CONFIG, then "
             "~/seren-observatory/seren-observatory.yaml, falling back to built-in "
             "defaults of 0.0.0.0:7777).")
    args = parser.parse_args()

    cfg = load_config(args.config)
    trust_system_store(cfg)
    app = create_app(cfg)

    print(f"[seren-observatory] listening on {cfg.host}:{cfg.port}")
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
