"""Import-path registry for stage functions used by the Lambda handlers.

Stage modules are written in parallel by different owners, so the cloud layer never imports them
at module load. ``resolve(name)`` imports the first candidate module that provides the function and
raises ``StageUnavailable`` with every path it tried when none does. A deployment can point a name at
another implementation with ``ANDAAZ_IMPL_<NAME>=package.module:function``.

``python -m andaaz.cloud.registry`` prints what resolves in the current image (exit 1 if anything
is missing), which is the smoke test to run after integrating a stage.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable
from typing import Any

# function name -> candidate modules, in order of preference (docs/ARCHITECTURE.md signatures).
STAGE_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "ingest_recording": ("andaaz.video.ingest",),
    "transcribe": ("andaaz.speech.transcribe",),
    "index_recording": ("andaaz.video.frames", "andaaz.video.timeline", "andaaz.video.index"),
    "discover_scenes": ("andaaz.video.discovery",),
    "build_requests": ("andaaz.video.requests",),
    "inspect_interval": ("andaaz.video.inspect",),
    "extract_claims": ("andaaz.extraction",),
    "retrieve_candidates": ("andaaz.alignment.retrieval", "andaaz.alignment.retrieve"),
    "verify_associations": ("andaaz.alignment.verify",),
    "resolve_graph": ("andaaz.resolution",),
    "replay_ledger": ("andaaz.replay",),
    "validate_graph": ("andaaz.validation",),
    "render_recipe": ("andaaz.render",),
}


class StageUnavailable(RuntimeError):
    """A stage function is not importable in this build (module not merged yet, or misnamed)."""


def _is_missing(exc: ModuleNotFoundError, module: str) -> bool:
    """True when the candidate module itself (or a parent package) is absent.

    A ``ModuleNotFoundError`` for some *other* name means the stage exists but one of its own
    imports is broken; that must surface as-is instead of being reported as "not merged yet".
    """
    missing = exc.name or ""
    return missing == module or module.startswith(missing + ".")


def candidates(name: str) -> list[str]:
    override = os.environ.get(f"ANDAAZ_IMPL_{name.upper()}")
    if override:
        return [override]
    if name not in STAGE_FUNCTIONS:
        raise StageUnavailable(f"unknown stage function {name!r}")
    return [f"{module}:{name}" for module in STAGE_FUNCTIONS[name]]


def resolve(name: str) -> Callable[..., Any]:
    tried: list[str] = []
    for path in candidates(name):
        module_name, _, attr = path.partition(":")
        attr = attr or name
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if not _is_missing(exc, module_name):
                raise
            tried.append(f"{path} (module not found)")
            continue
        fn = getattr(module, attr, None)
        if callable(fn):
            return fn
        tried.append(f"{path} (no callable {attr!r})")
    raise StageUnavailable(f"stage function {name!r} is not available in this build; tried: "
                           + "; ".join(tried))


def report() -> dict[str, str]:
    """``{function: "module:function" | "MISSING: ..."}`` for every registered stage function."""
    out: dict[str, str] = {}
    for name in STAGE_FUNCTIONS:
        try:
            fn = resolve(name)
            out[name] = f"{fn.__module__}:{fn.__name__}"
        except StageUnavailable as exc:
            out[name] = f"MISSING: {exc}"
    return out


def main() -> int:
    result = report()
    width = max(map(len, result))
    for name, where in result.items():
        print(f"{name:<{width}}  {where}")
    return 1 if any(v.startswith("MISSING") for v in result.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
