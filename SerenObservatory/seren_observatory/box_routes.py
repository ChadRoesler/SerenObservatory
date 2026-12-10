"""
This box's own updates (seren_observatory.box): the Updates tab.

    GET  /api/v1/box              the last check, the run going or the last one,
                                  and what is happening now (busy)
    POST /api/v1/box/check        ask pip what is behind; 202, follow GET /box
    POST /api/v1/box/update       move everything that is behind; 202 with the run
         {"services": ["seren-memory"]}   or just these
    GET  /api/v1/box/runs/{id}    one run

Nothing in a request reaches pip: a service is named by the manifest it has
here, and the version is always the newest pip would pick. (One version of one
service by hand is POST /api/v1/service/{name}/upgrade.) POSTs need the
Observatory token, like every other call that changes something.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import box

router = APIRouter(prefix="/api/v1/box", tags=["box"])


@router.get("")
async def get_box(request: Request) -> dict[str, Any]:
    return request.app.state.box.describe(request.app.version)


@router.post("/check")
async def post_check(request: Request):
    status, out = request.app.state.box.check()
    return JSONResponse(out, status_code=status)


@router.post("/update")
async def post_update(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - no body: everything that is behind
        body = None
    services = body.get("services") if isinstance(body, dict) else None
    if services is not None and not (isinstance(services, list) and services
                                     and all(isinstance(s, str) and s for s in services)):
        raise HTTPException(400, "services must be a list of service names, or left out for everything that is behind")
    status, out = request.app.state.box.update(services)
    return JSONResponse(out, status_code=status)


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    run = box.load(run_id)
    if run is None:
        raise HTTPException(404, f"no update run {run_id}")
    return {"ok": True, "run": run}
