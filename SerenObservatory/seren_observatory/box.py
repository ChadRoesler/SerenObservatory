"""
seren_observatory.box - keep the Seren apps on THIS box up to date, with no
cluster anywhere in the picture.

Lodestar drives upgrades across many boxes. A box that runs a Memory, a Loci,
a Hippocampus and a Callosum and nothing else has no use for nodes, offline
lists or a stash on another machine (9 Dec 2026: "its the cluster concepts
really, like its one box, my work box and thats it"). Everything that does the
upgrading was already here (seren_observatory.upgrades: the snapshot, the
config held and put back, the rollback). What was missing was the question
"what is behind?" and something to go down the list. That is this file.

CHECK. For each service the install ledger knows, pip's own dry run: what
would move, from what to what. pip and not the PyPI JSON the update badge
reads, because a work box may sit behind a package mirror or a proxy that only
pip has been told about, and the answer that matters is what pip would do.

RUN. A check, then each service that would move, one upgrade job at a time
(Upgrader). A service that fails is rolled back by its own job and the run
goes on, the same rule Lodestar keeps: the apps are upgraded apart. Nothing
that is current is touched.

ORDER. What an app needs goes before it. Each app says which apps it talks to
(the `peers` extra in its pyproject), so the order is read from that and there
is no list to keep. The Observatory is always last: its own upgrade ends the
process doing the run. The run is on disk as "restarting" before that starts,
and the Observatory that comes back closes it (finish_runs).

BACKUPS. Each job takes the service's own snapshot first. With no Lodestar
nothing pulls that snapshot to another machine: it is on this box's disk.

Runs are JSON in <upgrades>/runs. A check is not kept; it is asked again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any, Optional

from seren_sinew.atomic import write_json

from . import manifests, upgrades

log = logging.getLogger("seren_observatory.box")

KEEP_RUNS = 20
PIP_AT_ONCE = 3               # dry runs; each is its own venv's pip
BUSY_POLL_S = 1.0
RESTART_WAIT_S = 120.0        # how long a handed-off restart may take to end this process
OPEN = ("checking", "running", "restarting")


def runs_dir() -> Path:
    return upgrades.upgrades_dir() / "runs"


def save(run: dict[str, Any]) -> None:
    runs_dir().mkdir(parents=True, exist_ok=True)
    write_json(runs_dir() / f"{run['id']}.json", run)


def load(run_id: str) -> Optional[dict[str, Any]]:
    if not run_id or any(c in run_id for c in "/\\."):
        return None
    try:
        run = json.loads((runs_dir() / f"{run_id}.json").read_text(encoding="utf-8"))
        return run if isinstance(run, dict) and run.get("id") else None
    except (OSError, ValueError):
        return None


def recent(limit: int = KEEP_RUNS) -> list[dict[str, Any]]:
    d = runs_dir()
    if not d.is_dir():
        return []
    runs = [r for r in (load(p.stem) for p in d.glob("*.json")) if r]
    runs.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
    return runs[:limit]


def _prune() -> None:
    for r in recent(limit=10_000)[KEEP_RUNS:]:
        try:
            (runs_dir() / f"{r['id']}.json").unlink(missing_ok=True)
        except OSError:
            pass


# ── the order ────────────────────────────────────────────────────────────────

def in_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What an app needs before the app, this Observatory last, names settling
    the rest. Apps that need each other in a circle fall back to their names:
    the peer check still holds whichever one cannot go yet."""
    from packaging.requirements import InvalidRequirement, Requirement

    def names(r: dict[str, Any]) -> set[str]:
        out = set()
        for s in r.get("needs") or []:
            try:
                out.add(upgrades._canon(Requirement(s).name))
            except InvalidRequirement:
                continue
        return out

    by_name = {r["service"]: r for r in rows}
    mine = [n for n, r in by_name.items() if r.get("self")]
    rest = {n: r for n, r in by_name.items() if n not in mine}
    sorter = TopologicalSorter({
        n: {p for p, pr in rest.items() if p != n and upgrades._canon(pr["package"]) in names(r)}
        for n, r in rest.items()})
    order: list[str] = []
    try:
        sorter.prepare()
        while sorter.is_active():
            ready = sorted(sorter.get_ready())
            order += ready
            sorter.done(*ready)
    except CycleError:
        order = sorted(rest)
    return [by_name[n] for n in order + sorted(mine)]


# ── the check ────────────────────────────────────────────────────────────────

async def _row(name: str, inst: upgrades.Install, gate: asyncio.Semaphore) -> dict[str, Any]:
    async with gate:
        dry = await upgrades.Upgrader._dry_run(inst, None, list(upgrades.DEFAULT_WITH))
        dists = [inst.package, *upgrades.DEFAULT_WITH]
        names = list(dict.fromkeys(dists + [w["name"] for w in dry["would_install"]]))
        have = await asyncio.to_thread(upgrades.installed_versions, inst.python, names)
    moves = [{"name": upgrades._canon(w["name"]), "from": have.get(w["name"]), "to": w["version"]}
             for w in dry["would_install"]]
    version = have.get(inst.package)
    row: dict[str, Any] = {
        "service": name, "package": inst.package, "version": version, "latest": dry["version"] or version,
        "libs": {d: have.get(d) for d in upgrades.DEFAULT_WITH}, "moves": moves, "behind": bool(moves),
        "self": upgrades.is_self(inst), "needs": [f"{r.name}{r.specifier}" for r in upgrades.peer_needs(dry["requires"])],
        "held": [], "error": None, "_requires": dry["requires"]}
    if not dry["ok"]:
        row["error"] = "pip could not work out an upgrade"
        row["pip"] = upgrades._tail(dry["out"], 12)
    return row


def _installs() -> tuple[dict[str, upgrades.Install], list[str]]:
    """({service: its install}, [Seren services with no install record])."""
    found, unseen = {}, []
    for name, m in sorted(manifests.load_services().items()):
        inst = upgrades.find_install(m)
        if inst is not None:
            found[name] = inst
        elif name.lower().startswith("seren"):
            unseen.append(name)
    return found, unseen


def _ledgers() -> list[dict[str, Any]]:
    """Where the install records were looked for and how many were there. An
    Observatory running as LocalSystem looks in SYSTEM's profile and finds
    none; saying where it looked is how anybody works that out."""
    return [{"path": str(d), "records": len(list(d.glob("*.json"))) if d.is_dir() else None}
            for d in upgrades.ledger_dirs()]


async def look() -> dict[str, Any]:
    """Every service here pip can move, in the order a run would take them."""
    started = time.time()
    found, unseen = await asyncio.to_thread(_installs)
    gate = asyncio.Semaphore(PIP_AT_ONCE)
    rows = list(await asyncio.gather(*(_row(n, i, gate) for n, i in found.items())))
    # What each would become is what the others would be talking to.
    peers = [{"service": r["service"], "node": None, "package": r["package"], "version": r["latest"]} for r in rows]
    for r in rows:
        requires = r.pop("_requires")
        if r["behind"]:
            r["held"] = upgrades.check_peers(r["service"], r["package"], r["latest"], requires, peers)["problems"]
    rows = in_order(rows)
    return {"checked_at": time.time(), "took_seconds": round(time.time() - started, 1), "services": rows,
            "behind": [r["service"] for r in rows if r["behind"] and not r["held"] and not r["error"]],
            "unseen": unseen, "ledgers": _ledgers()}


# ── a run ────────────────────────────────────────────────────────────────────

def _fail(run: dict[str, Any], step: dict[str, Any], why: str) -> None:
    step["state"], step["error"] = "failed", why
    run["failed"].append(f"{step['service']}: {why}")


def _close_step(run: dict[str, Any], step: dict[str, Any], job: dict[str, Any]) -> None:
    step["before"], step["after"] = job.get("before"), job.get("after")
    if job.get("warning"):
        step["warning"] = job["warning"]
    state, why = job.get("state"), job.get("error")
    if state == "done":
        # pip can say yes and move nothing: its copy of the index may be ten
        # minutes old (15 Nov 2026, Symposium 5.5.0). Not an update, so not "done".
        was, now = job.get("before") or {}, job.get("after") or {}
        stuck = [m for m in step.get("moves") or [] if m["name"] in now and now[m["name"]] == was.get(m["name"])
                 and now[m["name"]] != m["to"]]
        if stuck:
            _fail(run, step, "it is running, but nothing moved: " + ", ".join(
                f"{m['name']} is still {now[m['name']]}, not {m['to']}" for m in stuck))
        else:
            step["state"] = "done"
    elif state == "held":
        step["state"], step["error"] = "held", why
        run["held"].append(f"{step['service']}: {why}")
    else:
        _fail(run, step, f"{(state or 'lost').replace('_', ' ')}" + (f": {why}" if why else ""))


def _close_run(run: dict[str, Any], state: Optional[str] = None) -> None:
    for s in run["steps"]:
        if s["state"] in ("pending", "running"):
            s["state"] = "not_started"
    moved = any(s["state"] == "done" for s in run["steps"])
    run["state"] = state or (("partial" if moved else "failed") if run["failed"] else "done")
    run["finished_at"] = time.time()
    save(run)


def finish_runs() -> list[str]:
    """At startup, after upgrades.finish_self_upgrades: close any run this
    Observatory's last process left open. "restarting" was its own upgrade,
    and the job says how that went; anything else was cut off."""
    closed = []
    for run in recent():
        if run.get("state") not in OPEN:
            continue
        run.setdefault("steps", [])
        run.setdefault("failed", [])
        run.setdefault("held", [])
        step = next((s for s in run["steps"] if s.get("state") == "running"), None)
        job = upgrades.load(step["job"]) if step and step.get("job") else None
        was = run["state"]
        if step and job and job.state in upgrades.TERMINAL:
            _close_step(run, step, job.as_dict())
        elif step:
            _fail(run, step, "the Observatory stopped before it finished"
                  + (f" (its job was at: {job.step or job.state})" if job else ""))
        if was == "restarting":
            _close_run(run)
        else:
            run["error"] = "the Observatory stopped in the middle of this run"
            _close_run(run, "interrupted")
        closed.append(run["id"])
    return closed


class Box:
    """One check or one run at a time, over the Observatory's one Upgrader."""

    def __init__(self, upgrader: upgrades.Upgrader) -> None:
        self.up = upgrader
        self.checked: Optional[dict[str, Any]] = None
        self.check_error: Optional[str] = None
        self.run: Optional[dict[str, Any]] = None
        self.doing: Optional[str] = None           # "checking" | "updating"
        self._task: Optional[asyncio.Task] = None

    @property
    def busy(self) -> Optional[str]:
        return self.doing if self._task is not None and not self._task.done() else None

    # ── check ─────────────────────────────────────────────────────────────
    def check(self) -> tuple[int, dict[str, Any]]:
        if self.busy:
            return 409, {"ok": False, "error": f"already {self.busy}", "busy": self.busy}
        self.doing = "checking"
        self._task = asyncio.ensure_future(self._check())
        return 202, {"ok": True, "busy": "checking"}

    async def _check(self) -> None:
        self.check_error = None
        try:
            self.checked = await look()
        except Exception as e:  # noqa: BLE001 - the page says why; a check never takes anything down
            log.exception("the check failed")
            self.check_error = f"{type(e).__name__}: {e}"

    # ── update ────────────────────────────────────────────────────────────
    def update(self, services: Optional[list[str]] = None) -> tuple[int, dict[str, Any]]:
        """Move everything that is behind, or just the named ones."""
        if self.busy:
            return 409, {"ok": False, "error": f"already {self.busy}", "busy": self.busy}
        if self.up.busy:
            return 409, {"ok": False, "error": "an upgrade is already running on this box"}
        if services:
            here = manifests.load_services()
            missing = [s for s in services if s not in here]
            if missing:
                return 404, {"ok": False, "error": "not installed on this box: " + ", ".join(missing)}
        run = {"id": time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6], "state": "checking",
               "services": services or None, "created_at": time.time(), "finished_at": None,
               "steps": [], "failed": [], "held": [], "error": None}
        save(run)
        self.run, self.doing = run, "updating"
        self._task = asyncio.ensure_future(self._go(run))
        return 202, {"ok": True, "run": run}

    async def _go(self, run: dict[str, Any]) -> None:
        # A cancel (this process being stopped) is let through on purpose: the
        # run stays open on disk and the next Observatory closes it.
        try:
            await self._steps(run)
            _close_run(run)
        except Exception as e:  # noqa: BLE001 - a run always ends with a state
            log.exception("update run %s crashed", run["id"])
            run["error"] = f"{type(e).__name__}: {e}"
            _close_run(run, "failed")
        _prune()
        log.info("update run %s: %s", run["id"], run["state"])
        self.doing = "checking"
        await self._check()

    async def _steps(self, run: dict[str, Any]) -> None:
        self.checked = seen = await look()
        want = run["services"]
        for r in seen["services"]:
            if want and r["service"] not in want:
                continue
            step = {"service": r["service"], "package": r["package"], "from": r["version"], "to": r["latest"],
                    "moves": r["moves"], "self": r["self"], "state": "pending"}
            run["steps"].append(step)
            if r["error"]:
                _fail(run, step, r["error"])
            elif not r["behind"]:
                step["state"] = "current"
            elif r["held"]:
                step["state"], step["error"] = "held", "; ".join(r["held"])
                run["held"].append(f"{r['service']}: {step['error']}")
        for name in want or []:
            if name not in {s["service"] for s in run["steps"]}:
                step = {"service": name, "state": "pending"}
                run["steps"].append(step)
                _fail(run, step, "no install record: not something pip put here")
        run["state"] = "running"
        save(run)
        for step in run["steps"]:
            if step["state"] == "pending":
                await self._step(run, step)
                save(run)

    async def _step(self, run: dict[str, Any], step: dict[str, Any]) -> None:
        while self.up.busy:                     # somebody upgrading one by hand, mid-run
            await asyncio.sleep(BUSY_POLL_S)
        name = step["service"]
        m = manifests.load_service(name)
        if m is None:
            _fail(run, step, "it is not installed any more")
            return
        status, out = self.up.start(name, m, None, list(upgrades.DEFAULT_WITH), True, f"update run {run['id']}")
        if status != 202:
            _fail(run, step, out.get("error") or f"would not start ({status})")
            return
        job, task = self.up.current, self.up._task
        step["state"], step["job"] = "running", job.id
        # Its own upgrade ends this process. On disk as that before the job
        # has had a turn of the loop, so whatever comes back can close it.
        if step["self"]:
            run["state"] = "restarting"
        save(run)
        await asyncio.wait({task})
        if job.state == "restarting":
            await asyncio.sleep(RESTART_WAIT_S)
            run["state"] = "running"
            _fail(run, step, f"the new version is installed, but nothing restarted the Observatory in {RESTART_WAIT_S:.0f}s")
            return
        run["state"] = "running"
        _close_step(run, step, job.as_dict())

    # ── what the page shows ───────────────────────────────────────────────
    def describe(self, version: str) -> dict[str, Any]:
        run = self.run or next(iter(recent(limit=1)), None)
        job = self.up.current if self.busy == "updating" and self.up.busy else None
        return {"ok": True, "version": version, "busy": self.busy, "check": self.checked,
                "check_error": self.check_error, "run": run,
                "job": {"id": job.id, "service": job.service, "state": job.state, "step": job.step} if job else None}
