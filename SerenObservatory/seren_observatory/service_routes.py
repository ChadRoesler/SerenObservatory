"""
/api/v1/service/{name}/* - per-service operations.

Universal verbs (live on every service that's installed):
    POST   /start              - invoke ~/start_<name>.sh
    POST   /stop               - invoke ~/stop_<name>.sh
    POST   /restart            - stop, wait for the port, start
    POST   /ensure             - start it if it is down and answer only when
                                  it is READY (seren_sinew.orchestration):
                                  body {"holder","reason","wait_seconds"}
    GET    /health             - quick port probe (or library-mode short-circuit)
    GET    /status             - pid + memory + uptime + port health
    GET    /logs?lines=N       - tail of ~/seren-logs/<name>.log
    GET    /manifest           - the raw <name>.json from the roster
                                  (~/.seren/services unless manifests_dir
                                  moves it - see manifests.py)

Service-specific verbs (live only when a handler module exists for the
service's KIND): see seren_observatory/services/<kind>.py for what each
exposes. A service reaches its kind's verbs under its own name: its manifest
says what it is ("handler": "llama", or the "implementation" the installers
write), and KindRouting below hands the request over.

DISCOVERED PER REQUEST, NOT AT STARTUP. The universal verbs are ONE router
with `{name}` as a path parameter, and the manifest is loaded when the
request arrives. That is what makes "drop a manifest in the roster
(~/.seren/services/) and it's live" true: the manifests docstring promised it and
/system/services delivered it, but the old code built one router per
installed service at boot, so a service installed afterwards was LISTED
and yet every lifecycle verb for it 404'd until the observatory restarted.
Lodestar saw that as "agent unreachable". Now the only thing bound at
import time is the handler modules, which are code, not installs - and each
of those loads its own manifest per request and 404s honestly if it is
absent.

Returns 404 if the service isn't installed on this node - callers can
distinguish "this node doesn't have whisper" (404) from "whisper is broken".
A start/stop that RAN and failed returns 200 with ok:false and the script's
stderr, never a 500: a 500 is what Lodestar reads as "the node did not
answer", and then the operator loses the one line that says why.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, HTTPException, Request
from starlette.routing import Match, Mount

from . import lifecycle, manifests, services as services_pkg

router = APIRouter(prefix="/api/v1/service", tags=["service"])


def _installed(name: str) -> dict:
    m = manifests.load_service(name)
    if m is None:
        raise HTTPException(404, f"{name} not installed on this node")
    return m


@router.get("/{name}/manifest")
async def get_manifest(name: str):
    return _installed(name)


@router.post("/{name}/start")
async def post_start(name: str):
    return await lifecycle.start(_installed(name))


@router.post("/{name}/ensure")
async def post_ensure(name: str, request: Request):
    """The Observatory's link in the chain: hippocampus =>
    Lodestar => Observatory => start llama => wait until llama is up => say
    so. One call, one answer, and the answer is 'ready' or why not."""
    from seren_sinew.orchestration import EnsureRequest
    m = _installed(name)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - no body is a plain ensure with the defaults
        body = None
    req = EnsureRequest.from_dict(body if isinstance(body, dict) else None)
    return await lifecycle.ensure_ready(m, req.wait_seconds)


@router.post("/{name}/stop")
async def post_stop(name: str):
    return await lifecycle.stop(_installed(name))


@router.post("/{name}/restart")
async def post_restart(name: str):
    m = _installed(name)
    # Itself, on Windows: answer, then leave, and NSSM starts it again. An sc
    # stop from inside the request killed the answer (20 Oct 2026).
    from .upgrades import restart_self_via_nssm
    handed = await restart_self_via_nssm(m)
    if handed is not None:
        return handed
    # Itself, under systemd: queue the restart and answer; a blocking one is
    # killed by the stop it asks for (lifecycle._systemd_restart).
    from .system_routes import _is_an_observatory
    me = _is_an_observatory(m) and manifests.service_type(m) == "systemd"
    res = await (lifecycle.restart(m, detach=True) if me else lifecycle.restart(m))
    if me and res.get("ok"):
        res = {**res, "handed_to": "systemd", "note": "the restart is queued; this process ends when it begins"}
    return res


@router.get("/{name}/health")
async def get_health(name: str):
    m = _installed(name)
    # Library-mode services (coral) - no port to probe. Report installed=true
    # and let the caller decide what "healthy" means for them.
    if not manifests.service_has_port(m):
        return {"ok": True, "library_mode": True, "service": name}
    return await lifecycle.probe_port(m)


@router.get("/{name}/status")
async def get_status(name: str):
    return await lifecycle.status(_installed(name))


@router.post("/{name}/orchestrated")
async def post_orchestrated(name: str, request: Request):
    """Mark a service as started on demand (or not): body
    {"orchestrated": true|false}. Off then reads as idle, not unhealthy, in
    /system/health and on the glance. A POST, so the interlock applies. An
    ensure that starts a service sets this by itself."""
    _installed(name)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    flag = (body or {}).get("orchestrated", True)
    if isinstance(flag, str):
        flag = flag.strip().lower() in ("1", "true", "yes", "on")
    try:
        m = manifests.set_orchestrated(name, bool(flag))
    except FileNotFoundError:
        raise HTTPException(404, f"no manifest file for {name}")
    except OSError as e:
        raise HTTPException(500, f"could not write {name}'s manifest: {e}")
    return {"ok": True, "service": name, "orchestrated": bool(flag), "manifest": m}


@router.get("/{name}/logs")
async def get_logs(name: str, lines: int = 100):
    m = _installed(name)
    if lines < 1 or lines > 10_000:
        raise HTTPException(400, "lines must be between 1 and 10000")
    return await lifecycle.tail_log(m, lines=lines)


_SERVICE_PATH = re.compile(r"^/api/v1/service/([^/]+)/(.+)$")


class KindRouting:
    """A service's own verbs, under whatever the service is called.

    The specific handlers are mounted under a kind's name
    (/api/v1/service/llama/models). A service of that kind with a name of its
    own ("hippocampus-llama": llama.cpp run for one job) matched none of
    them, so it could be started and stopped and nothing else. This hands a
    request for such a service to its kind's handler, which then loads the
    manifest of the service that was asked for (services.serving).

    It steps in only when all of these hold, and otherwise passes the request
    on untouched:
      - the path is /api/v1/service/<name>/<rest>, and <name> is not itself a
        kind (those already have their routes)
      - no route answers the path as it stands (a universal verb such as
        /start or /manifest always wins, exactly as it does for a kind's
        own name)
      - <name> is installed here and its manifest names a kind (services.kind_of)
      - that kind's handler has a route for <rest> and this method

    Pure ASGI, and added first so it sits nearest the routes: the logging and
    the auth outside it see the path that was asked for, and the name it sets
    is in the same context the endpoint runs in.
    """

    def __init__(self, app) -> None:
        self.app = app

    @staticmethod
    def _answered(scope) -> bool:
        # Every route and every included router, but no Mount: a mount answers
        # for its whole prefix (the viewer's files), which says nothing here.
        # Depending on the FastAPI installed, an included router's routes sit
        # in this list themselves or behind one entry that matches for them.
        return any(not isinstance(r, Mount) and r.matches(scope)[0] == Match.FULL
                   for r in scope["app"].router.routes)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or "app" not in scope:
            return await self.app(scope, receive, send)
        m = _SERVICE_PATH.match(scope.get("path") or "")
        if not m or m.group(1) in services_pkg.HANDLERS or self._answered(scope):
            return await self.app(scope, receive, send)
        name, rest = m.group(1), m.group(2)
        manifest = manifests.load_service(name)
        kind = services_pkg.kind_of(manifest) if manifest else None
        if not kind:
            return await self.app(scope, receive, send)
        path = f"/api/v1/service/{kind}/{rest}"
        as_kind = {**scope, "path": path, "raw_path": quote(path).encode("ascii")}
        if not self._answered(as_kind):
            return await self.app(scope, receive, send)
        token = services_pkg._SERVING_AS.set(name)
        try:
            await self.app(as_kind, receive, send)
        finally:
            services_pkg._SERVING_AS.reset(token)


def register_all_services(app: FastAPI) -> list[str]:
    """Mount the universal router and every service-specific handler.

    Returns the names that have handler modules. Handlers are mounted whether
    or not the service is installed right now - each one loads its manifest
    per request and 404s if it is missing - so installing a service later
    needs no restart for its specific verbs either.
    """
    app.include_router(router)
    # What each service keeps, and snapshots of it, through this node
    # (stores_routes): the same four verbs for every service that has them.
    from .stores_routes import router as stores_router
    app.include_router(stores_router)
    mounted: list[str] = []
    for name in sorted(services_pkg.HANDLERS):
        specific = APIRouter(prefix=f"/api/v1/service/{name}", tags=[f"service:{name}"])
        services_pkg.HANDLERS[name](specific)
        app.include_router(specific)
        mounted.append(name)
    return mounted
