"""
seren-observatory - main FastAPI app.

Run with:
    seren-observatory                          # via the installed console script
    python -m seren_observatory                # config-aware entry (--config/-c)
    python -m seren_observatory.app            # directly from the source tree
    uvicorn seren_observatory.app:app          # ASGI server pointing at module app

or via systemd / a launcher. Listens on 0.0.0.0:7777 by default.

Config: host/port resolve via config.load_config() (defaults < yaml's server:
block < env vars). The bearer token is loaded SEPARATELY from the secrets
file (default ~/.seren/secrets.json; $SEREN_OBSERVATORY_SECRETS or the yaml's
server.secrets_path move it) by auth.load_token() - it's a safety interlock,
not a config field. See config.py for why. The services roster (default
~/.seren/services; $SEREN_OBSERVATORY_MANIFESTS or server.manifests_dir move
it) is resolved per request by manifests.resolve_manifests_dir.
"""
from __future__ import annotations

import html
import os
import logging
from pathlib import Path

from seren_meninges.viewer import _default_favicon
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from . import __version__, manifests
from .auth import BearerAuthMiddleware, load_token, resolve_secrets_path
from .config import ObservatoryConfig, load_config, trust_system_store
from seren_sinew.request_log import RequestLoggingMiddleware
from .service_routes import KindRouting, register_all_services
from .system_routes import router as system_router

from seren_meninges import get_version
from seren_meninges.viewer import render_from_dir

# Version via the shared SerenMeninges helper: the installed wheel's
# setuptools-scm metadata, falling back to the package __version__ for an
# editable/dev checkout where dist metadata may be absent. get_version never
# raises - the same one-liner the rest of the family uses, replacing the old
# hand-rolled importlib.metadata block that drifted from the others.
APP_VERSION = get_version("seren-observatory", fallback=__version__)
log = logging.getLogger("seren_observatory")
ACCENT = "#f59056"

def create_app(cfg: ObservatoryConfig | None = None) -> FastAPI:
    # cfg is accepted so the config-aware entry points (python -m seren_observatory)
    # can pass a resolved config. When called with no arg (e.g. the
    # module-level `app` below, or `uvicorn seren_observatory.app:app`), fall back to
    # load_config() so behaviour is identical either way. cfg currently carries
    # host/port; those are consumed by the caller that runs uvicorn, so the app
    # body doesn't need them - but we resolve it anyway so a future need (e.g.
    # surfacing the bind in the root page) has it on hand without another load.
    # It also carries secrets_path, which the auth interlock below does use,
    # and manifests_dir, which every roster read does.
    cfg = cfg or load_config()
    manifests.configure(cfg.manifests_dir)

    app = FastAPI(
        title="SerenObservatory",
        version=APP_VERSION,
        description="Per-node management plane. Manifest-driven service "
                    "lifecycle, status, and orchestration. Bearer token auth "
                    "on everything except /api/v1/system/{ping,version}.",
    )

    # Request logging - wraps every request, captures timing + status +
    # 500 tracebacks. Logs go to BOTH stderr (journalctl) AND a rotating
    # file at ~/seren-logs/observatory-requests.log (no sudo needed to read).
    #
    # MUST be added BEFORE auth so we log auth-rejected requests too -
    # that's actually one of the most useful debug signals ("dashboard
    # is failing - is the bearer token wrong, or is the route 500ing?")
    #
    # Starlette/FastAPI middleware order: LIFO at request time. So adding
    # RequestLoggingMiddleware FIRST means it runs LAST on the way in
    # (closest to the route), and FIRST on the way out - wrapping the
    # entire chain. Adding auth SECOND means auth runs BEFORE logging on
    # request, which is wrong. We want logging OUTERMOST.
    #
    # Correct stack (request flow top→bottom):
    #     RequestLoggingMiddleware  (logs everything, including 401s)
    #       BearerAuthMiddleware    (rejects unauthed, logging sees the rejection)
    #         <route handler>
    #
    # FastAPI add_middleware adds in REVERSE order at runtime, so we add
    # auth FIRST (will run inner) and logging SECOND (will run outer).
    # Resolve the secrets file ONCE and hand the same path to the loader, the
    # middleware's 503 message, and the root page - so what the operator is
    # told to write is exactly what was read.
    secrets_path = resolve_secrets_path(cfg.secrets_path)
    app.state.secrets_path = secrets_path          # other per-node keys live there too (comfy's civitai_key)
    token = load_token(secrets_path)
    app.state.has_token = bool(token)              # the carabiner routes stay shut without one, GETs too
    # KindRouting goes on before both, so it runs innermost, next to the routes.
    app.add_middleware(KindRouting)
    app.add_middleware(BearerAuthMiddleware, expected_token=token,
                       secrets_path=secrets_path)
    app.add_middleware(
        RequestLoggingMiddleware,
        service_name="seren-observatory",
        env_prefix="SEREN_AGENT",
    )

    # ── Update checker ─────────────────────────────────────────────
    # "is there a newer seren-lodestar". Cosmetic: it polls on a TTL, never
    # in the request path, and every failure mode is a status string rather
    # than an exception.
    #
    # The try/except guards the IMPORT, because a Meninges older than the
    # one that introduced updates.py has no such module. Note this gate is
    # DELIBERATELY VISIBLE - app.state.updates stays None and the info route
    # reports status="unavailable" with a reason. A silent fallback here
    # would render as "you're up to date", which is the exact failure shape
    # that let mcp 2.0.0 quietly delete every /mcp endpoint in the family.
    try:
        from seren_meninges.updates import UpdateChecker
        app.state.updates = UpdateChecker(
            "seren-observatory",
            enabled=cfg.updates.enabled,
            index_url=cfg.updates.index_url,
            ttl_seconds=cfg.updates.check_interval_hours * 3600.0,
            allow_prerelease=cfg.updates.allow_prerelease,
            fallback_version=APP_VERSION,
        )
    # Catch EVERYTHING, not just ImportError. This whole feature is cosmetic -
    # seren_meninges/version.py states the contract: a version read must never
    # crash startup. A too-narrow catch here already bit us: cfg.updates was
    # missing, the AttributeError sailed past `except ImportError`, and five
    # services failed to boot on a feature that only draws a badge.
    except Exception as exc:
        app.state.updates = None
        log.info("update checking unavailable (%s)", exc)

    # The receiving end of a ripple (seren_observatory.ripple): a hippocampus
    # on another node asks the model on THIS box, and the command runs as the
    # person. Off until ripple.enabled.
    from .ripple import RippleRunner
    app.state.ripple = RippleRunner(cfg.ripple)

    # The carabiners clipped here, for Lodestar's Rack (seren_observatory.
    # carabiner_routes): run as the same person a ripple runs as. Off until
    # carabiners.enabled.
    from .carabiner_routes import make_runner
    app.state.kbh = make_runner(cfg)
    # Which carabiners are on the box at all, Rack or no Rack (seren_observatory.
    # carabiner_inventory): /system/carabiners and /system/node read the
    # Rack's folder from here.
    app.state.carabiners = cfg.carabiners

    # Root info page - no service data, just links + auth status indicator
    @app.get("/", response_class=HTMLResponse)
    async def root() -> str:
        node = manifests.load_node()
        host = html.escape(str((node or {}).get("hostname", "unknown")))
        auth_state = "configured" if token else f"DISABLED (no token in {html.escape(str(secrets_path))})"
        # Resolved here, not captured at startup, so the page names the
        # directories the roster is actually read from on this request.
        roster = " + ".join(html.escape(f"{p}/*.json") + f" ({label})"
                            for label, p in manifests.rosters())
        node_file = html.escape(str(manifests.node_path()))
        favIcon = _default_favicon(ACCENT)
        return f"""<!doctype html>
<html><head><title>SerenObservatory - {host}</title>
{favIcon}
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<style>
  /* Dark, in the glance's own palette (viewer/ui/styles.css): this page is
     what a browser lands on at the node's address, usually at night. */
  :root {{ color-scheme: dark; --bg: #14141f; --panel: #1f2036; --line: #33365a;
           --text: #e6e8f5; --muted: #9aa0c8; --accent: {ACCENT}; }}
  html {{ background: var(--bg); }}
  body {{ font-family: system-ui, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem;
          background: var(--bg); color: var(--text); line-height: 1.5; }}
  h1 {{ color: var(--accent); font-weight: 600; margin-bottom: .2rem; }}
  h2 {{ color: var(--muted); font-size: 1rem; font-weight: 600; text-transform: uppercase;
        letter-spacing: .06em; border-bottom: 1px solid var(--line); padding-bottom: .3rem; margin-top: 2rem; }}
  p, li {{ color: var(--text); }}
  a {{ color: var(--accent); text-decoration: none; }}
  a:hover, a:focus {{ text-decoration: underline; }}
  dl {{ display: grid; grid-template-columns: max-content 1fr; gap: .35rem 1rem; background: var(--panel);
        border: 1px solid var(--line); border-radius: 8px; padding: 1rem 1.2rem; }}
  dt {{ color: var(--muted); }}
  dd {{ margin: 0; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; }}
  ul {{ padding-left: 1.2rem; }}
  li {{ margin: .3rem 0; overflow-wrap: anywhere; }}
  .foot {{ color: var(--muted); font-size: .85rem; overflow-wrap: anywhere; }}
</style></head>
<body>
<h1>SerenObservatory</h1>
<p>Per-node management plane for the Seren cluster.</p>
<dl>
  <dt>Hostname:</dt> <dd>{host}</dd>
  <dt>Observatory version:</dt> <dd>{APP_VERSION}</dd>
  <dt>Auth:</dt> <dd>{auth_state}</dd>
</dl>
<h2>Endpoints</h2>
<ul>
  <li><a href="/viewer">/viewer</a> - the glance: this node's vitals and services</li>
  <li><a href="/docs">/docs</a> - interactive API docs (Swagger)</li>
  <li><a href="/api/v1/system/ping">/api/v1/system/ping</a> - public liveness</li>
  <li><a href="/api/v1/system/version">/api/v1/system/version</a> - public version</li>
  <li>/api/v1/system/{{node, services, carabiners, health, reclaim}} - auth required</li>
  <li>/api/v1/box, /api/v1/box/{{check, update}} - this box's own updates - auth required</li>
  <li>/api/v1/service/{{name}}/{{start, stop, restart, health, status, logs, manifest}} - auth required</li>
</ul>
<p class="foot">Source of truth: {roster} + {node_file}</p>
</body></html>"""

    # The Observatory glance - on the shared SerenMeninges baseplate.
    @app.get("/viewer", response_class=HTMLResponse)
    async def viewer() -> str:
        # Node vitals, thermals, health rollup, and the service roster with
        # lifecycle controls. PUBLIC route (the HTML shell needs no auth - see
        # auth.PUBLIC_PATHS); its /api/v1/* fetches carry the token from the
        # shell's key modal. With no token provisioned the read-only glance
        # still works (safe GETs stay open); the action buttons fail closed
        # (503) until the secrets file exists - the deliberate interlock,
        # surfaced in the UI instead of hidden.
        return render_from_dir(
            Path(__file__).resolve().parent / "viewer" / "ui",
            title="SerenObservatory",
            brand="Seren<b>Observatory</b>",
            subtitle=f"v{APP_VERSION} · per-node watch plane",
            accent="#f59056",
        )

    # Upgrades (seren_observatory.upgrades): one job at a time per node. A job
    # left "restarting" was this Observatory upgrading itself; the version that
    # came up closes it.
    from . import upgrades
    upgrades.configure(cfg.installed_dir)
    from .upgrade_routes import router as upgrade_router
    app.state.upgrader = upgrades.Upgrader()
    try:
        closed = upgrades.finish_self_upgrades()
        if closed:
            log.info("closed self-upgrade job(s): %s", ", ".join(closed))
    except Exception as exc:  # noqa: BLE001 - a job file never stops the Observatory starting
        log.info("could not read upgrade jobs (%s)", exc)

    # The Updates tab (seren_observatory.box): this box's own services, checked
    # and upgraded from here with no Lodestar. After finish_self_upgrades: a
    # run that ended in this Observatory's own upgrade reads that job.
    from . import box
    from .box_routes import router as box_router
    app.state.box = box.Box(app.state.upgrader)
    try:
        for run_id in box.finish_runs():
            log.info("closed update run: %s", run_id)
    except Exception as exc:  # noqa: BLE001 - nor does a run file
        log.info("could not read update runs (%s)", exc)

    # System routes (ping, version, node, services, health, reclaim)
    from .carabiner_routes import router as carabiner_router
    app.include_router(system_router)
    app.include_router(upgrade_router)
    app.include_router(box_router)
    app.include_router(carabiner_router)

    # Service routes: one universal router that discovers manifests per
    # request, plus the service-specific handlers (code, not installs).
    mounted = register_all_services(app)
    print(f"[seren-observatory] service verbs discover manifests per request "
          f"from {' + '.join(str(p) for _, p in manifests.rosters())}; "
          f"specific handlers mounted for: {mounted}")

    return app


def __getattr__(name: str):
    """`uvicorn seren_observatory.app:app` still works - the app is built the
    first time something asks for it, not at import. Building it at import
    meant `python -m seren_observatory` constructed the app twice (once here,
    once in main), read the token twice, and printed the mount line twice.
    """
    if name == "app":
        built = create_app()
        globals()["app"] = built
        return built
    raise AttributeError(name)


if __name__ == "__main__":
    import uvicorn

    # Direct `python -m seren_observatory.app` path. Resolve config the same way the
    # console script does so host/port behave identically. (`python -m
    # seren_observatory` -> __main__.py is the preferred, --config-aware entry.)
    _cfg = load_config()
    uvicorn.run(create_app(_cfg), host=_cfg.host, port=_cfg.port, log_level="info")


def main() -> None:
    """Console-script entry point: `seren-observatory` (declared in pyproject.toml).

    Resolves config (defaults < yaml < env) and runs uvicorn. The CLI --config
    flag is handled by __main__.py (`python -m seren_observatory`); the bare
    console-script reads $SEREN_AGENT_CONFIG / the conventional path / defaults.
    """
    import uvicorn

    cfg = load_config()
    trust_system_store(cfg)
    uvicorn.run(
        "seren_observatory.app:app",
        host=cfg.host,
        port=cfg.port,
        log_level="info",
        reload=False,
    )
