"""Which service a kind's handler is answering for, on this request.

A leaf module with no imports from the package, so every handler can read it.
See services/__init__.py (kind_of) and service_routes.py (KindRouting) for
why and how it is set.
"""
from __future__ import annotations

import contextvars

_SERVING_AS: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "seren_observatory_serving_as", default=None)


def serving(kind: str) -> str:
    """The name of the service a handler of `kind` should load right now: the
    kind's own name ("llama") unless this request came in for another service
    of the same kind ("hippocampus-llama"), in which case that one."""
    return _SERVING_AS.get() or kind
