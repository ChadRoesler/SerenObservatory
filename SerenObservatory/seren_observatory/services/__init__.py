"""
Per-service handler modules.

Each module under `observatory.services.<name>` exposes a `register(router, name)`
function that maps service-specific endpoints onto the given FastAPI router.
The router is already prefixed with `/api/v1/service/{name}`, so handlers
just declare their sub-paths.

Example skeleton (see kokoro.py for a real one):

    def register(router):
        @router.get("/voices")
        async def list_voices(...): ...

The observatory's main app calls these per-service register functions only for
services that have a manifest entry on this node - un-installed services
are silently absent from the API.
"""
from __future__ import annotations

from typing import Callable

from fastapi import APIRouter

# Import each service's handler module here. They're optional - if a module
# is missing or fails to import, that service gets generic lifecycle
# endpoints only (start/stop/health/etc) without specifics.
from . import comfy, coral, kokoro, listener, llama, speaker, whisper
from ._serving import _SERVING_AS, serving  # noqa: F401 - re-exported: the routing sets it, handlers read it

# Map of service name → register(router) function
#
# NOTE: chroma was retired here. Memory is now its own standalone service
# (SerenMemory - github.com/ChadRoesler/SerenMemory) running off-cluster on
# a non-Jetson host, so the observatory no longer manages a chroma service. See
# the topology docs. If a stale chroma manifest lingers on a node, the
# loader just gives it generic lifecycle endpoints (get_handler returns
# None) - harmless, but you should wipe it with seren-wipe.sh.
HANDLERS: dict[str, Callable[[APIRouter], None]] = {
    "comfy":   comfy.register,
    "coral":   coral.register,
    "kokoro":  kokoro.register,
    "listener": listener.register,
    "llama":   llama.register,
    "speaker": speaker.register,
    "whisper": whisper.register,
}


# WHAT A SERVICE IS, WHATEVER IT IS CALLED (design note, 1 Dec 2026). The
# handlers above are mounted under a kind's name, and each used to load the
# manifest of exactly that name. A node that runs llama.cpp for one job under
# a name of its own (a consolidator's small model as "hippocampus-llama",
# beside another node's "llama" for chat) had every lifecycle verb and none of
# its kind's: no shelf to list, fetch into or switch, and the first new model
# trained for it could not be brought over. So a manifest says what it is:
#   "handler": "llama"             said outright; or
#   "implementation": "llama.cpp"  what the installers already write.
# A request for such a service under its own name is handed to its kind's
# handler (service_routes.KindRouting), which loads THAT service's manifest.
IMPLEMENTATIONS: dict[str, str] = {
    "llama.cpp": "llama",
    "whisper.cpp": "whisper", "faster-whisper": "whisper",
    "kokoro-fastapi": "kokoro",
    "comfyui": "comfy",
}


def kind_of(manifest: dict) -> str | None:
    """The handler kind a manifest names, or None when it names none this
    node has code for. An explicit `handler` is the last word, right or
    wrong: one that matches no handler is not second-guessed from the
    implementation."""
    said = str(manifest.get("handler") or "").strip().lower()
    if said:
        return said if said in HANDLERS else None
    return IMPLEMENTATIONS.get(str(manifest.get("implementation") or "").strip().lower())


def get_handler(name: str) -> Callable[[APIRouter], None] | None:
    """Return the register function for the service, or None if no specific
    handlers exist for it (only generic lifecycle endpoints available)."""
    return HANDLERS.get(name)
