"""
What a service on this node keeps, and snapshots of it - reached through the
Observatory, so the cluster head needs one address per node.

    GET  /api/v1/service/{name}/stores                        what it keeps, and its snapshots
    POST /api/v1/service/{name}/stores/snapshot               take one now  {"reason": "..."}
    GET  /api/v1/service/{name}/stores/snapshots              list them
    GET  /api/v1/service/{name}/stores/snapshots/{id}/archive one snapshot, as a tar.gz
    POST /api/v1/service/{name}/stores/snapshots/{id}/rehearse a restore's dry run of one of its own
    POST /api/v1/service/{name}/stores/rehearse               the same, of a snapshot sent as a tar.gz body
                                                              (Lodestar, from its stash)

These are the service's own routes (seren_sinew.stores - Memory and Loci
have them), proxied. The Observatory finds the service from its manifest
(port / health_url) and presents the SERVICE'S bearer, read from the config
the manifest names, by the same rules the service reads it (inline, env var,
keyring) - the way the Starwright cards' seren-mcp-headers helper does. No
token is copied anywhere; Lodestar holds the Observatory's token and nothing
else. Sinew holds the mechanism, services configure
themselves, Lodestar requests, pulls and stashes.

The Observatory's own interlock applies: a POST (take a snapshot) needs the
Observatory token like every other mutating call. A service without the store
routes answers 404, which comes back as 404 here: "this one keeps no
snapshots" is a plain answer.
"""
from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from seren_sinew.request_log import request_id_hooks

from . import manifests

router = APIRouter(prefix="/api/v1/service", tags=["stores"])

TIMEOUT = 120.0            # a snapshot copies a store; an archive carries one
ARCHIVE_TIMEOUT = 1800.0   # an archive of pictures, streamed: a long read, never held whole
REHEARSE_TIMEOUT = 900.0   # a rehearsal copies a store, opens it and replays its tombstones


def service_base_url(manifest: dict[str, Any]) -> Optional[str]:
    """Where the service listens: health_url minus its path, else the port."""
    h = manifest.get("health_url")
    if h:
        u = urlsplit(str(h))
        if u.scheme and u.netloc:
            return urlunsplit((u.scheme, u.netloc, "", "", ""))
    port = manifest.get("port")
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    return f"http://127.0.0.1:{port}" if port > 0 else None


def service_bearer(manifest: dict[str, Any]) -> str:
    """The service's own bearer, from the config its manifest names, by the
    service's own rules. "" when there is none (a service on defaults, or no
    config_path in the manifest)."""
    path = manifest.get("config_path")
    if not path:
        return ""
    try:
        from seren_meninges.config import ServerConfig, read_yaml
        return ServerConfig.from_dict((read_yaml(str(path)) or {}).get("server")).resolve_bearer() or ""
    except Exception:  # noqa: BLE001 - no bearer: the service answers 401 and that is reported as such
        return ""


def _target(name: str) -> tuple[str, dict[str, str]]:
    m = manifests.load_service(name)
    if m is None:
        raise HTTPException(404, f"{name} not installed on this node")
    base = service_base_url(m)
    if not base:
        raise HTTPException(409, f"{name} has no port to reach it on")
    tok = service_bearer(m)
    return base, ({"Authorization": f"Bearer {tok}"} if tok else {})


async def _forward(name: str, method: str, path: str, body: Optional[dict] = None,
                   content: Optional[bytes] = None, timeout: float = TIMEOUT) -> httpx.Response:
    base, headers = _target(name)
    try:
        async with httpx.AsyncClient(timeout=timeout, event_hooks=request_id_hooks(asynchronous=True)) as client:
            if content is not None:
                return await client.request(method, base + path, content=content,
                                            headers={**headers, "Content-Type": "application/gzip"})
            return await client.request(method, base + path, headers=headers, json=body)
    except httpx.RequestError as e:
        raise HTTPException(502, f"{name} did not answer: {e}")


def _relay(name: str, r: httpx.Response, says_its_own_404: bool = False) -> Any:
    if r.status_code == 404 and not says_its_own_404:
        raise HTTPException(404, f"{name} keeps no snapshots (no store routes, or backup.enabled is off)")
    if r.status_code == 401:
        raise HTTPException(502, f"{name} refused the Observatory: its bearer could not be read from its config")
    try:
        body = r.json()
    except ValueError:
        body = {"ok": False, "error": r.text[:300]}
    if r.status_code >= 400:
        raise HTTPException(r.status_code, (body or {}).get("error") or f"{name} answered {r.status_code}")
    return body


@router.get("/{name}/stores")
async def get_stores(name: str):
    return _relay(name, await _forward(name, "GET", "/stores"))


@router.get("/{name}/stores/snapshots")
async def get_snapshots(name: str):
    return _relay(name, await _forward(name, "GET", "/stores/snapshots"))


@router.post("/{name}/stores/snapshot")
async def post_snapshot(name: str, request: Request):
    reason = "asked through the Observatory"
    try:
        body = await request.json()
        reason = str((body or {}).get("reason") or reason)[:200]
    except Exception:  # noqa: BLE001 - no body is fine
        pass
    return _relay(name, await _forward(name, "POST", "/stores/snapshot", {"reason": reason}))


async def _stream(name: str, path: str, keep: tuple[str, ...], timeout: float = ARCHIVE_TIMEOUT) -> StreamingResponse:
    """A GET to the service, its body streamed through: never held in this
    process whole. A non-200 answer is relayed the way the JSON routes do."""
    base, headers = _target(name)
    client = httpx.AsyncClient(timeout=timeout, event_hooks=request_id_hooks(asynchronous=True))
    try:
        r = await client.send(client.build_request("GET", base + path, headers=headers), stream=True)
    except httpx.RequestError as e:
        await client.aclose()
        raise HTTPException(502, f"{name} did not answer: {e}")
    if r.status_code != 200:
        await r.aread()
        await r.aclose()
        await client.aclose()
        _relay(name, r, says_its_own_404=True)              # raises with the service's reason

    async def body():
        try:
            async for chunk in r.aiter_bytes():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()
    return StreamingResponse(body(), media_type=r.headers.get("content-type") or "application/octet-stream",
                             headers={k: v for k, v in r.headers.items() if k.lower() in keep})


# ── the gallery: what a Workbench's make_image kept, relayed ─────────────────
# GET /api/v1/service/{name}/gallery[/{day}[/{name}]] -> the service's own
# /gallery routes, with its own bearer, the file streamed. Lodestar fronts
# this for the cluster (seren_lodestar.routes.gallery). 15 Oct 2026.
_GALLERY_SEG = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@router.get("/{name}/gallery")
@router.get("/{name}/gallery/{rest:path}")
async def get_gallery(name: str, rest: str = ""):
    parts = [p for p in rest.split("/") if p]
    if len(parts) > 2 or any(not _GALLERY_SEG.match(p) or ".." in p for p in parts):
        raise HTTPException(400, "a gallery path is <day>[/<name>], with no path in either")
    path = "/gallery" + "".join(f"/{p}" for p in parts)
    if len(parts) == 2:
        return await _stream(name, path, ("content-type", "content-length", "content-disposition",
                                          "x-content-type-options", "content-security-policy"))
    return _relay(name, await _forward(name, "GET", path), says_its_own_404=True)


@router.post("/{name}/gallery/keep")
async def post_gallery_keep(name: str, request: Request):
    """{name, data (base64), note?} -> the service's own POST /gallery/keep,
    with its own bearer: a picture from elsewhere in the house put in this
    box's gallery, where Memory here may keep it (2 Dec 2026; Lodestar fronts
    it, seren_lodestar.routes.gallery). The service's refusal - not a
    picture, too big - comes back as it said it."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "send the picture as JSON: {name, data, note?}")
    if not isinstance(body, dict):
        raise HTTPException(400, "send the picture as JSON: {name, data, note?}")
    r = await _forward(name, "POST", "/gallery/keep", body, timeout=120.0)
    if r.status_code >= 400 and r.status_code != 401:
        try:
            said = r.json()
        except ValueError:
            said = {}
        raise HTTPException(r.status_code, (said or {}).get("detail") or (said or {}).get("error")
                            or f"{name} answered {r.status_code}")
    return _relay(name, r, says_its_own_404=True)


@router.get("/{name}/stores/snapshots/{snapshot_id}/archive")
async def get_archive(name: str, snapshot_id: str, since: Optional[str] = None):
    """One snapshot's archive, streamed through from the service: a store of
    pictures is not held in this process whole. `since` (a snapshot the
    puller holds) is passed on; the service answers with only what changed
    and names the snapshot to link the rest from in X-Seren-Since (see
    seren_sinew.stores). 15 Oct 2026."""
    if "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
        raise HTTPException(400, "a snapshot id has no path in it")
    since = (since or "").strip()
    if "/" in since or "\\" in since or ".." in since:
        raise HTTPException(400, "a snapshot id has no path in it")
    path = f"/stores/snapshots/{snapshot_id}/archive" + (f"?since={since}" if since else "")
    return await _stream(name, path, ("content-disposition", "content-length", "x-seren-snapshot",
                                      "x-seren-service", "x-seren-since"))


@router.post("/{name}/stores/snapshots/{snapshot_id}/rehearse")
async def post_rehearse(name: str, snapshot_id: str):
    """A restore's dry run of one of the service's own snapshots. The report
    comes back as the service made it: "ok" says whether the snapshot passed."""
    if "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
        raise HTTPException(400, "a snapshot id has no path in it")
    r = await _forward(name, "POST", f"/stores/snapshots/{snapshot_id}/rehearse", timeout=REHEARSE_TIMEOUT)
    return _relay(name, r, says_its_own_404=True)


@router.post("/{name}/stores/rehearse")
async def post_rehearse_sent(name: str, request: Request):
    """A restore's dry run of a snapshot sent as a tar.gz body: how Lodestar
    proves what it has stashed can be put back on this node. Nothing is
    restored and nothing is kept; the service answers with its report."""
    data = await request.body()
    if not data:
        raise HTTPException(400, "send the snapshot's tar.gz as the body")
    r = await _forward(name, "POST", "/stores/rehearse", content=data, timeout=REHEARSE_TIMEOUT)
    return _relay(name, r)
