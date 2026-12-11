"""Bundled connector catalog: keyless, public data APIs grouped by category (one YAML manifest per source).

Layout: ``catalog/<category>/<source>.yaml``. Every endpoint carries ``sample_params`` so ``nectre-gate check``
can call it live and confirm it still returns data.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..executor import CallError, Executor
from ..importers import import_source
from ..models import Source
from ..registry import Registry

CATALOG_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = CATALOG_DIR.parent
BUNDLES = {"demo": PACKAGE_DIR / "demo_sources", "weather": PACKAGE_DIR / "weather_sources"}


def categories() -> list[str]:
    return sorted(p.name for p in CATALOG_DIR.iterdir() if p.is_dir() and not p.name.startswith("_"))


def manifest_paths(category: str | None = None) -> list[Path]:
    cats = [category] if category else categories()
    unknown = set(cats) - set(categories())
    if unknown:
        raise ValueError(f"unknown category {sorted(unknown)}; known: {', '.join(categories())}")
    return sorted(p for c in cats for p in (CATALOG_DIR / c).glob("*.yaml"))


def load(category: str | None = None) -> list[Source]:
    return [import_source(str(p)) for p in manifest_paths(category)]


def bundled_by_category() -> list[tuple[str, Source]]:
    """Every bundled source with its category (catalog categories, plus 'demo' and 'weather' for the older bundles)."""
    out = [(c, s) for c in categories() for s in load(c)]
    for name, d in BUNDLES.items():
        out += [(name, import_source(str(p))) for p in sorted(d.glob("*.yaml"))]
    return out


def all_bundled() -> list[Source]:
    """Catalog plus the demo and weather bundles."""
    out = load()
    for d in BUNDLES.values():
        out += [import_source(str(p)) for p in sorted(d.glob("*.yaml"))]
    return out


def _size(data: Any) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        lists = [len(v) for v in data.values() if isinstance(v, list)]
        return max(lists) if lists else len(data)
    return len(str(data)) if data else 0


def check(sources: list[Source], executor: Executor | None = None, pause: float = 0.0) -> list[dict[str, Any]]:
    """Call every endpoint that has sample_params; a pass is HTTP 200 with non-empty data."""
    if executor is None:
        reg = Registry(":memory:")
        for s in sources:
            reg.upsert(s)
        executor = Executor(reg)
    rows = []
    for s in sources:
        for ep in s.endpoints:
            if ep.sample_params is None:
                continue
            key = f"{s.id}.{ep.id}"
            t0 = time.monotonic()
            try:
                env = executor.call(key, ep.sample_params)
                n = _size(env.data)
                ok = env.status == 200 and n > 0
                note = "" if ok else (f"HTTP {env.status}" if env.status != 200 else "empty response")
                rows.append({"endpoint": key, "ok": ok, "ms": int((time.monotonic() - t0) * 1000), "items": n,
                             "as_of": env.as_of, "note": note})
            except CallError as e:
                rows.append({"endpoint": key, "ok": False, "ms": int((time.monotonic() - t0) * 1000), "items": 0,
                             "as_of": "", "note": str(e)[:100]})
            if pause:
                time.sleep(pause)
    return rows
