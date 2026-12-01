"""
A service's own verbs, under whatever the service is called.

The specific handlers are mounted under a kind's name (/service/llama/models).
A node that ran llama.cpp for one job under a name of its own could start and
stop it and nothing else: no shelf to list, fetch into or switch, so the first
new model trained for it could not be brought over (1 Dec 2026). Pinned here:

- a manifest says what it is, by `handler` or by the `implementation` the
  installers write, and its service reaches its kind's verbs under its own name
- those verbs act on THAT service's manifest: its models folder, its env file
- two services of one kind on a node stay apart, and the name does not leak
  from one request into the next
- the universal verbs are untouched, and a service of no known kind has none
  of a kind's verbs
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from seren_observatory import services
from seren_observatory.app import create_app
from seren_observatory.services import llama

NAME = "drafting-llama"         # llama.cpp, run on this node for one job


def _install(home: Path, name: str, model: str, **manifest) -> tuple[Path, Path]:
    """A llama-shaped service with its own models folder and env file."""
    models = home / f"{name}-models"
    models.mkdir()
    (models / model).write_bytes(b"GGUF" + b"\0" * 64)
    env = home / f"{name}.env"
    env.write_text(f"# what {name} serves\nLLAMA_MODEL={models / model}\nLLAMA_CTX=8192\n")
    (home / ".seren" / "services" / f"{name}.json").write_text(json.dumps({
        "schema_version": 1, "service": name, "service_type": "pid_file", "port": 8090,
        "serviceSpecific": {"models_dir": str(models), "config_path": str(env)}, **manifest}))
    return models, env


@pytest.fixture()
def node(fake_home: Path) -> Path:
    (fake_home / ".seren" / "secrets.json").write_text(json.dumps({"observatory_token": "tok"}))
    return fake_home


@pytest.fixture()
async def client(node):
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test",
                           headers={"Authorization": "Bearer tok"}) as c:
        yield c


def _names(listed: dict) -> list[str]:
    return [m["name"] for m in listed["models"]]


def test_a_manifest_says_what_it_is():
    assert services.kind_of({"implementation": "llama.cpp"}) == "llama"
    assert services.kind_of({"implementation": "LLAMA.CPP "}) == "llama"
    assert services.kind_of({"handler": "llama"}) == "llama"
    assert services.kind_of({"handler": "whisper", "implementation": "llama.cpp"}) == "whisper", "said outright wins"
    assert services.kind_of({"handler": "abacus", "implementation": "llama.cpp"}) is None, "and is not second-guessed"
    assert services.kind_of({}) is None and services.kind_of({"implementation": "something-else"}) is None
    assert set(services.IMPLEMENTATIONS.values()) <= set(services.HANDLERS), "every kind named has a handler"


async def test_a_service_reaches_its_kinds_verbs_under_its_own_name(client, node):
    models, env = _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    listed = await client.get(f"/api/v1/service/{NAME}/models")
    assert listed.status_code == 200, listed.text
    assert _names(listed.json()) == ["small-Q5_K_M.gguf"] and listed.json()["models_dir"] == str(models)
    assert (await client.get(f"/api/v1/service/{NAME}/model")).json()["serving"]["current"].endswith("small-Q5_K_M.gguf")
    assert (await client.get(f"/api/v1/service/{NAME}/models/fetch")).json() == {"state": "idle"}
    # the kind's own name is a different service, and it is not installed here
    gone = await client.get("/api/v1/service/llama/models")
    assert gone.status_code == 404 and "llama not installed" in gone.text


async def test_said_outright_works_with_no_implementation(client, node):
    _install(node, NAME, "small-Q5_K_M.gguf", handler="llama")
    assert _names((await client.get(f"/api/v1/service/{NAME}/models")).json()) == ["small-Q5_K_M.gguf"]


async def test_a_fetch_and_a_switch_land_in_that_services_own_folder_and_env(client, node, monkeypatch):
    models, env = _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    monkeypatch.setattr(llama, "FETCH", llama.Fetch())
    llama.FETCH.transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"GGUF" + b"\1" * 4096))
    r = await client.post(f"/api/v1/service/{NAME}/models/fetch",
                          json={"url": "http://node-b:7258/dl/abc/trained-Q5_K_M.gguf", "name": "trained-Q5_K_M.gguf"})
    assert r.status_code == 200, r.text
    for _ in range(100):
        st = (await client.get(f"/api/v1/service/{NAME}/models/fetch")).json()
        if st["state"] != "fetching":
            break
        time.sleep(0.05)
    assert st["state"] == "done", st
    assert (models / "trained-Q5_K_M.gguf").is_file()
    r = await client.put(f"/api/v1/service/{NAME}/model", json={"name": "trained-Q5_K_M.gguf"})
    assert r.status_code == 200, r.text
    text = env.read_text()
    assert f"LLAMA_MODEL={models / 'trained-Q5_K_M.gguf'}" in text
    assert f"LLAMA_MODEL_PREVIOUS={models / 'small-Q5_K_M.gguf'}" in text and "LLAMA_CTX=8192" in text
    assert (await client.delete(f"/api/v1/service/{NAME}/models/small-Q5_K_M.gguf")).status_code == 200
    assert (await client.delete(f"/api/v1/service/{NAME}/models/trained-Q5_K_M.gguf")).status_code == 409, "the one it serves"


async def test_two_of_a_kind_stay_apart_and_the_name_does_not_leak(client, node):
    _install(node, "llama", "chat-Q5_K_M.gguf", implementation="llama.cpp")
    _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    for _ in range(2):          # back and forth: the second round would show a name left behind
        assert _names((await client.get(f"/api/v1/service/{NAME}/models")).json()) == ["small-Q5_K_M.gguf"]
        assert _names((await client.get("/api/v1/service/llama/models")).json()) == ["chat-Q5_K_M.gguf"]
    assert services.serving("llama") == "llama", "nothing is set outside a request"


async def test_the_universal_verbs_are_untouched(client, node):
    _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    m = await client.get(f"/api/v1/service/{NAME}/manifest")
    assert m.status_code == 200 and m.json()["service"] == NAME, "its own manifest, not its kind's"
    assert (await client.get(f"/api/v1/service/{NAME}/status")).status_code == 200


async def test_no_kind_no_verbs_and_no_service_no_anything(client, node):
    _install(node, "plain", "x-Q5_K_M.gguf")                        # says nothing about what it is
    _install(node, "odd", "y-Q5_K_M.gguf", handler="abacus")        # names a kind this node has no code for
    for name in ("plain", "odd", "never-installed"):
        assert (await client.get(f"/api/v1/service/{name}/models")).status_code == 404, name
    assert (await client.get("/api/v1/service/plain/manifest")).status_code == 200
    # a verb its kind does not have stays a 404 under its own name too
    _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    assert (await client.get(f"/api/v1/service/{NAME}/no-such-verb")).status_code == 404


async def test_it_is_still_behind_the_bearer(node):
    _install(node, NAME, "small-Q5_K_M.gguf", implementation="llama.cpp")
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as anon:
        assert (await anon.get(f"/api/v1/service/{NAME}/models")).status_code == 401
