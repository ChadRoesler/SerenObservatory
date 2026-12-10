"""
This box's own updates (seren_observatory.box): a check, a run, no cluster.

pip, the restarts and health are replaced; the ledger lookup, the jobs, the
run files and the routes are real. Pinned here:

- the check is pip's dry run: what moves, from what to what, shared libraries
  included, and a current service is not behind
- what an app needs goes before it, this Observatory last, and apps that need
  each other in a circle still get an order
- an app held by a peer that the same run moves is not held
- a run moves only what is behind; one failing is rolled back and the rest go on
- a held service is left alone and said
- pip saying yes and moving nothing is a failure, not "done"
- the Observatory's own upgrade: the run is on disk as "restarting" before the
  job starts, and the next Observatory closes it; a run cut off any other way
  is "interrupted"
- one thing at a time; POST needs the token; a name that is not here is a 404
- a Seren service with no install record is named, with where it was looked for
"""
from __future__ import annotations

import asyncio
import json
import re

import pytest
from httpx import ASGITransport, AsyncClient

from seren_observatory import box, lifecycle, upgrades
from seren_observatory.app import create_app

OBS = {"Authorization": "Bearer obs-secret"}
MEM, LOCI, CC, OBSV = "seren-memory", "seren-loci", "seren-corpus-callosum", "seren-observatory"


class Fake:
    """Each venv: what is installed, and what the index would bring."""

    def __init__(self, home):
        self.home = home
        self.venvs: dict[str, dict] = {}              # python path -> {pkg, have, new, needs, new_needs}
        self.installed: list[str] = []                # packages pip really installed, in order
        self.dead_pip: set[str] = set()               # the dry run fails
        self.sick: set[str] = set()                   # unhealthy on the new version
        self.lying: set[str] = set()                  # pip says yes and moves nothing
        self.state_at_install: list = []

    def add(self, pkg, have, new=None, needs=(), new_needs=None, sinew=("5.12.0", None), ledger=True):
        root = self.home / "root"
        app, venv = root / "apps" / pkg, root / "venvs" / pkg
        app.mkdir(parents=True)
        (app / f"{pkg}.yaml").write_text("server: {}\n")
        for rel in ("bin/python", "Scripts/python.exe"):
            (venv / rel).parent.mkdir(parents=True, exist_ok=True)
            (venv / rel).write_text("")
        (self.home / ".seren" / "services" / f"{pkg}.json").write_text(json.dumps({
            "schema_version": 2, "service": pkg, "service_type": "systemd", "systemd_unit": f"{pkg}.service",
            "port": 7000 + len(self.venvs), "config_path": str(app / f"{pkg}.yaml"), "app_dir": str(app)}))
        if not ledger:
            return
        (self.home / ".seren" / "installed" / f"{pkg}.json").write_text(json.dumps({
            "service": pkg, "package": pkg, "version": have, "venv": str(venv),
            "config": str(app / f"{pkg}.yaml"), "app_dir": str(app), "extras": {}}))
        new_vs = {pkg: new or have, "seren-sinew": sinew[1] or sinew[0], "seren-meninges": "6.3.0"}
        self.venvs[upgrades.venv_python(str(venv))] = {
            "pkg": pkg, "have": {pkg: have, "seren-sinew": sinew[0], "seren-meninges": "6.3.0"}, "new": new_vs,
            "needs": list(needs), "new_needs": list(new_needs if new_needs is not None else needs)}

    def of(self, pkg):
        return next(v for v in self.venvs.values() if v["pkg"] == pkg)

    @staticmethod
    def _requires(needs):
        return ["seren-sinew>=5.4"] + [f'{n}; extra == "peers"' for n in needs]

    def run(self, argv, timeout):
        v = self.venvs[argv[0]]
        out = ""
        if argv[1] == "-c" and argv[2] == upgrades._VERSIONS:
            out = json.dumps({d: v["have"].get(d) for d in argv[3:]})
        elif argv[1] == "-c" and argv[2] == upgrades._REQUIRES:
            out = json.dumps(self._requires(v["needs"]))
        elif "--dry-run" in argv:
            if v["pkg"] in self.dead_pip:
                return {"ok": False, "exit_code": 1, "out": "ERROR: no matching distribution"}
            out = json.dumps({"install": [
                {"metadata": {"name": n, "version": new,
                              **({"requires_dist": self._requires(v["new_needs"])} if n == v["pkg"] else {})}}
                for n, new in v["new"].items() if v["have"].get(n) != new]})
        elif "--upgrade" in argv:
            self.installed.append(v["pkg"])
            self.state_at_install.append([r["state"] for r in box.recent()])
            if v["pkg"] not in self.lying:
                v["have"] = dict(v["new"])
                v["needs"] = v["new_needs"]
        elif argv[1:4] == ["-m", "pip", "install"]:                   # the rollback
            for s in (a for a in argv[4:] if "==" in a):
                n, _, ver = s.partition("==")
                v["have"][re.sub(r"\[.*\]", "", n)] = ver
        return {"ok": True, "exit_code": 0, "out": out}

    async def restart(self, manifest, detach=False):
        return {"ok": True}

    async def probe(self, manifest):
        pkg = manifest["service"]
        v = self.of(pkg)
        return {"ok": not (pkg in self.sick and v["have"][pkg] == v["new"][pkg])}


@pytest.fixture()
def fake(fake_home, monkeypatch):
    (fake_home / ".seren" / "installed").mkdir()
    (fake_home / ".seren" / "secrets.json").write_text(json.dumps({"observatory_token": "obs-secret"}))
    monkeypatch.delenv("SEREN_INSTALLED_DIR", raising=False)
    f = Fake(fake_home)
    monkeypatch.setattr(upgrades, "_run", f.run)
    for name in ("restart", "start", "stop"):
        monkeypatch.setattr(lifecycle, name, f.restart)
    monkeypatch.setattr(lifecycle, "probe_port", f.probe)
    monkeypatch.setattr(upgrades, "HEALTH_POLL_S", 0.01)
    monkeypatch.setattr(upgrades, "HEALTH_WAIT_S", 1.0)
    monkeypatch.setattr(box, "BUSY_POLL_S", 0.01)
    real_wait = upgrades.wait_healthy

    async def quick(manifest, wait_seconds):
        return await real_wait(manifest, 1.0)
    monkeypatch.setattr(upgrades, "wait_healthy", quick)

    async def snapshot(name, reason):
        return {"ok": True, "id": "snap", "snapshot": {"id": "snap"}}
    monkeypatch.setattr(upgrades, "take_snapshot", snapshot)
    return f


@pytest.fixture()
async def c(fake):
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=OBS) as client:
        client.app = app
        yield client


async def _idle(c, tries=2000):
    for _ in range(tries):
        d = (await c.get("/api/v1/box")).json()
        if not d["busy"]:
            return d
        await asyncio.sleep(0.01)
    raise AssertionError(f"never finished: {d}")


async def _update(c, **body):
    r = await c.post("/api/v1/box/update", json=body)
    assert r.status_code == 202, r.text
    return await _idle(c)


def _states(d):
    return {s["service"]: s["state"] for s in d["run"]["steps"]}


async def test_the_check_is_what_pip_would_move(fake, c):
    fake.add(MEM, "5.14.0", "5.15.0", sinew=("5.4.0", "5.12.0"))
    fake.add(LOCI, "5.12.0")
    assert (await c.get("/api/v1/box")).json()["check"] is None, "nothing asks pip until somebody does"
    assert (await c.post("/api/v1/box/check")).status_code == 202
    d = await _idle(c)
    rows = {r["service"]: r for r in d["check"]["services"]}
    assert rows[MEM]["version"] == "5.14.0" and rows[MEM]["latest"] == "5.15.0"
    assert rows[MEM]["moves"] == [{"name": MEM, "from": "5.14.0", "to": "5.15.0"},
                                  {"name": "seren-sinew", "from": "5.4.0", "to": "5.12.0"}]
    assert not rows[LOCI]["behind"] and d["check"]["behind"] == [MEM]
    assert "_requires" not in rows[MEM]
    assert fake.installed == [] and d["run"] is None


async def test_a_stale_library_alone_is_behind(fake, c):
    fake.add(MEM, "5.15.0", sinew=("5.4.0", "5.12.0"))
    d = await _update(c)
    assert _states(d) == {MEM: "done"} and fake.of(MEM)["have"]["seren-sinew"] == "5.12.0"


async def test_a_run_moves_what_is_behind_needs_first_and_nothing_else(fake, c):
    fake.add(CC, "5.11.0", "5.12.0", needs=["seren-memory>=5.2", "seren-loci>=5.0"])
    fake.add(MEM, "5.14.0", "5.15.0")
    fake.add(LOCI, "5.12.0")
    d = await _update(c)
    assert d["run"]["state"] == "done"
    assert _states(d) == {LOCI: "current", MEM: "done", CC: "done"}
    assert fake.installed == [MEM, CC], "the Callosum sorts first by name and goes after what it reads"
    assert d["check"]["behind"] == [], "the table is asked again after a run"
    assert upgrades.recent()[0].snapshot["id"] == "snap", "with nobody pulling a copy, the job takes its own"


async def test_a_peer_the_same_run_moves_holds_nothing(fake, c):
    fake.add(MEM, "5.14.0", "5.15.0")
    fake.add(CC, "5.11.0", "5.12.0", needs=["seren-memory>=5.2"], new_needs=["seren-memory>=5.15"])
    d = await _update(c)
    assert _states(d) == {MEM: "done", CC: "done"}, d["run"]


async def test_a_peer_too_old_holds_it_and_says_so(fake, c):
    fake.add(MEM, "5.1.0")
    fake.add(CC, "5.11.0", "5.12.0", new_needs=["seren-memory>=5.15"])
    d = await _update(c)
    assert _states(d) == {MEM: "current", CC: "held"} and fake.installed == []
    assert upgrades.recent() == [], "the check already knew; no job was started to find out"
    assert "seren-memory>=5.15" in d["run"]["held"][0] and d["run"]["state"] == "done"
    row = next(r for r in d["check"]["services"] if r["service"] == CC)
    assert row["held"] and d["check"]["behind"] == []


async def test_one_failing_is_rolled_back_and_the_rest_go_on(fake, c):
    fake.add(LOCI, "5.11.0", "5.12.0")
    fake.add(MEM, "5.14.0", "5.15.0")
    fake.sick.add(LOCI)
    d = await _update(c)
    assert _states(d) == {LOCI: "failed", MEM: "done"} and d["run"]["state"] == "partial"
    assert fake.of(LOCI)["have"][LOCI] == "5.11.0" and "rolled back" in d["run"]["failed"][0]


async def test_pip_not_resolving_one_does_not_stop_the_others(fake, c):
    fake.add(LOCI, "5.11.0", "5.12.0")
    fake.add(MEM, "5.14.0", "5.15.0")
    fake.dead_pip.add(LOCI)
    d = await _update(c)
    assert _states(d) == {LOCI: "failed", MEM: "done"}
    row = next(r for r in d["check"]["services"] if r["service"] == LOCI)
    assert row["error"] and "no matching distribution" in " ".join(row["pip"])


async def test_pip_saying_yes_and_moving_nothing_is_not_done(fake, c):
    fake.add(MEM, "5.14.0", "5.15.0")
    fake.lying.add(MEM)
    d = await _update(c)
    assert _states(d) == {MEM: "failed"} and d["run"]["state"] == "failed"
    assert "still 5.14.0, not 5.15.0" in d["run"]["failed"][0]


async def test_just_the_one_asked_for(fake, c):
    fake.add(LOCI, "5.11.0", "5.12.0")
    fake.add(MEM, "5.14.0", "5.15.0")
    d = await _update(c, services=[MEM])
    assert _states(d) == {MEM: "done"} and fake.installed == [MEM]
    assert (await c.post("/api/v1/box/update", json={"services": ["nope"]})).status_code == 404
    for bad in ([], "seren-memory", [1], [""]):
        assert (await c.post("/api/v1/box/update", json={"services": bad})).status_code == 400


async def test_one_thing_at_a_time_and_only_with_the_token(fake, c, monkeypatch):
    fake.add(MEM, "5.14.0", "5.15.0")
    bare = AsyncClient(transport=ASGITransport(app=c.app), base_url="http://test")
    for path in ("check", "update"):
        assert (await bare.post(f"/api/v1/box/{path}")).status_code == 401
    assert (await bare.get("/api/v1/box")).status_code == 401
    await bare.aclose()
    gate, real = asyncio.Event(), box.look

    async def slow():
        await gate.wait()
        return await real()
    monkeypatch.setattr(box, "look", slow)
    assert (await c.post("/api/v1/box/check")).status_code == 202
    assert (await c.get("/api/v1/box")).json()["busy"] == "checking"
    assert (await c.post("/api/v1/box/check")).status_code == 409
    assert (await c.post("/api/v1/box/update")).status_code == 409
    gate.set()
    await _idle(c)
    assert fake.installed == []


async def test_a_check_that_breaks_says_why(fake, c, monkeypatch):
    async def broken():
        raise RuntimeError("pip is on fire")
    monkeypatch.setattr(box, "look", broken)
    await c.post("/api/v1/box/check")
    assert "pip is on fire" in (await _idle(c))["check_error"]
    d = await _update(c)
    assert d["run"]["state"] == "failed" and "pip is on fire" in d["run"]["error"]


async def test_a_service_with_no_install_record_is_named(fake, c):
    fake.add(MEM, "5.15.0", ledger=False)
    await c.post("/api/v1/box/check")
    d = await _idle(c)
    assert d["check"]["unseen"] == [MEM] and d["check"]["services"] == []
    where = d["check"]["ledgers"][-1]
    assert where["records"] == 0 and where["path"].endswith("installed")
    d = await _update(c, services=[MEM])
    assert _states(d) == {MEM: "failed"} and "no install record" in d["run"]["failed"][0]


# ── the Observatory's own ────────────────────────────────────────────────────

def _observatory_is_me(fake, monkeypatch):
    me = fake.of(OBSV)
    monkeypatch.setattr(upgrades, "is_self", lambda inst: inst.package == OBSV)
    monkeypatch.setattr(box, "RESTART_WAIT_S", 30.0)
    return me


async def test_its_own_upgrade_is_last_and_the_next_observatory_closes_the_run(fake, c, monkeypatch):
    fake.add(OBSV, "5.11.0", "5.12.0")
    fake.add(MEM, "5.14.0", "5.15.0")
    _observatory_is_me(fake, monkeypatch)
    r = await c.post("/api/v1/box/update")
    run_id = r.json()["run"]["id"]
    for _ in range(1000):
        job = next((j for j in upgrades.recent() if j.service == OBSV), None)
        if job and job.state == "restarting":
            break
        await asyncio.sleep(0.01)
    assert fake.installed == [MEM, OBSV]
    assert fake.state_at_install[-1] == ["restarting"], "on disk before pip ran, so a death any time after is closed"
    c.app.state.box._task.cancel()                               # this process ends
    await asyncio.sleep(0)
    assert box.load(run_id)["state"] == "restarting"

    import importlib.metadata
    monkeypatch.setattr(importlib.metadata, "version", lambda d: "5.12.0")
    create_app()                                                 # the one that comes back
    run = box.load(run_id)
    assert run["state"] == "done" and [s["state"] for s in run["steps"]] == ["done", "done"]
    assert run["finished_at"]


async def test_a_restart_nobody_makes_is_said(fake, c, monkeypatch):
    fake.add(OBSV, "5.11.0", "5.12.0")
    _observatory_is_me(fake, monkeypatch)
    monkeypatch.setattr(box, "RESTART_WAIT_S", 0.05)
    d = await _update(c)
    assert _states(d) == {OBSV: "failed"} and "nothing restarted" in d["run"]["failed"][0]


async def test_a_run_cut_off_is_interrupted_not_lost(fake, c):
    run = {"id": "20261209-010101-abcdef", "state": "running", "services": None, "created_at": 1.0, "finished_at": None,
           "steps": [{"service": MEM, "state": "done"}, {"service": LOCI, "state": "running", "job": "gone"},
                     {"service": CC, "state": "pending"}], "failed": [], "held": [], "error": None}
    box.save(run)
    create_app()
    run = box.load(run["id"])
    assert run["state"] == "interrupted" and [s["state"] for s in run["steps"]] == ["done", "failed", "not_started"]
    assert box.finish_runs() == [], "closed once"
    assert (await c.get(f"/api/v1/box/runs/{run['id']}")).json()["run"]["state"] == "interrupted"
    assert (await c.get("/api/v1/box/runs/nope")).status_code == 404
    assert upgrades.recent() == [], "a run is not mistaken for a job"


@pytest.mark.parametrize("status, body, ok, says", [
    (404, {"detail": "Not Found"}, True, "keeps no snapshots"),
    (405, {"detail": "Method Not Allowed"}, True, "keeps no snapshots"),      # the Callosum's DELETE /stores/{name}
    (500, {"detail": "the disk is full"}, False, "the disk is full"),
    (500, None, False, "HTTP 500"),
    (200, {"ok": True, "snapshot": {"id": "s1"}}, True, None),
])
async def test_a_service_with_no_snapshot_route_is_a_skip_and_a_refusal_says_why(monkeypatch, status, body, ok, says):
    import httpx
    from seren_observatory import stores_routes

    async def answer(*a, **k):
        return httpx.Response(status, **({"json": body} if body is not None else {"text": "<html>"}))
    monkeypatch.setattr(stores_routes, "_forward", answer)
    got = await upgrades.take_snapshot(CC, "before upgrade")
    assert got["ok"] is ok and (says is None or says in (got.get("skipped") or got.get("error")))


# ── the order ────────────────────────────────────────────────────────────────

def _r(service, needs=(), me=False):
    return {"service": service, "package": service, "needs": list(needs), "self": me}


def test_the_order_is_what_needs_what():
    rows = [_r(CC, ["seren-memory>=5", "seren-loci>=5"]), _r("seren-hippocampus", ["seren-memory>=4.5"]),
            _r(LOCI), _r(MEM), _r("seren-aaa", me=True), _r("seren-workbench", ["seren-corpus-callosum>=5"])]
    got = [r["service"] for r in box.in_order(rows)]
    assert got == [LOCI, MEM, CC, "seren-hippocampus", "seren-workbench", "seren-aaa"]


def test_two_that_need_each_other_still_have_an_order():
    rows = [_r(MEM, ["seren-loci>=5"]), _r(LOCI, ["seren-memory>=5"]), _r(OBSV, me=True), _r(CC, ["not a requirement!!"])]
    assert [r["service"] for r in box.in_order(rows)] == [CC, LOCI, MEM, OBSV]
