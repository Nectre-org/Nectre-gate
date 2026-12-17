"""Choosing which data sources Nectre-gate exposes, with the terms of each one in view.

Enabled = registered in the registry (what the MCP server serves). A source whose terms are `restricted`
(non-commercial, research-only, no redistribution, ...) can only be enabled after the user accepts those terms. The
acceptance is recorded with a hash of the terms, so a change in a provider's terms asks again.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from . import catalog
from .models import Source
from .registry import Registry
from .router import Router

LEVELS = ("open", "conditions", "restricted")
LEVEL_LABEL = {"open": "OPEN", "conditions": "COND", "restricted": "RESTRICTED"}
LEVEL_MEANING = {
    "open": "open licence, no usage restrictions",
    "conditions": "usable with obligations: attribution, provider terms of service or rate limits",
    "restricted": "limits on who may use it or how; you must accept the terms to enable it",
}


def terms_hash(source: Source) -> str:
    t = source.terms
    blob = json.dumps({"level": t.level, "commercial_use": t.commercial_use, "restrictions": t.restrictions, "url": t.url},
                      sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def commercial_label(source: Source) -> str:
    return {True: "allowed", False: "not allowed", None: "unclear (check the terms)"}[source.terms.commercial_use]


class Acceptances:
    """Which restricted terms the user accepted. Stored as JSON next to the registry database."""

    def __init__(self, path: Path | None):
        self.path = path
        self._data: dict[str, dict] = {}
        if path and path.exists():
            self._data = json.loads(path.read_text(encoding="utf-8") or "{}")

    @classmethod
    def for_registry(cls, registry: Registry) -> "Acceptances":
        return cls(None if str(registry.path) == ":memory:" else registry.path.parent / "terms-accepted.json")

    def accepted(self, source: Source) -> bool:
        if source.terms.level != "restricted":
            return True
        rec = self._data.get(source.id)
        return bool(rec) and rec.get("terms_hash") == terms_hash(source)

    def accept(self, source: Source) -> None:
        self._data[source.id] = {
            "terms_hash": terms_hash(source),
            "accepted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "restrictions": source.terms.restrictions,
            "url": source.terms.url,
        }
        self._save()

    def revoke(self, source_id: str) -> None:
        if self._data.pop(source_id, None) is not None:
            self._save()

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, indent=2, sort_keys=True), encoding="utf-8")


@dataclass
class Entry:
    category: str
    source: Source
    enabled: bool  # currently registered
    selected: bool  # what the user wants
    custom: bool = False  # registered by hand (nectre-gate add), not from a bundle: shown, not managed here

    @property
    def id(self) -> str:
        return self.source.id

    @property
    def level(self) -> str:
        return self.source.terms.level


class NeedsAcceptance(Exception):
    """Selecting this source requires accepting its restricted terms first."""

    def __init__(self, source: Source):
        super().__init__(f"{source.id} has restricted terms that must be accepted first")
        self.source = source


class Selection:
    def __init__(self, registry: Registry, acceptances: Acceptances | None = None,
                 bundled: list[tuple[str, Source]] | None = None):
        self.registry = registry
        self.acceptances = acceptances or Acceptances.for_registry(registry)
        registered = {s.id: s for s in registry.all()}
        bundled = bundled if bundled is not None else catalog.bundled_by_category()
        seen: set[str] = set()
        self.entries: list[Entry] = []
        for cat, src in bundled:
            if src.id in seen:
                continue
            seen.add(src.id)
            on = src.id in registered
            self.entries.append(Entry(cat, src, on, on))
        for sid, src in registered.items():
            if sid not in seen:
                self.entries.append(Entry("custom", src, True, True, custom=True))
        order = list(dict.fromkeys(e.category for e in self.entries))  # keep a category's sources together
        self.entries.sort(key=lambda e: (order.index(e.category), e.id))
        self._by_id = {e.id: e for e in self.entries}

    # --- queries -----------------------------------------------------------------------------------------------------
    def get(self, source_id: str) -> Entry:
        if source_id not in self._by_id:
            raise KeyError(f"unknown source {source_id!r}; see `nectre-gate sources list`")
        return self._by_id[source_id]

    def categories(self) -> list[str]:
        return list(dict.fromkeys(e.category for e in self.entries))

    def filter(self, category: str | None = None, level: str | None = None, text: str | None = None,
               enabled: bool | None = None) -> list[Entry]:
        out = []
        q = (text or "").lower()
        for e in self.entries:
            if category and e.category != category:
                continue
            if level and e.level != level:
                continue
            if enabled is not None and e.enabled != enabled:
                continue
            if q and q not in f"{e.id} {e.source.name} {e.source.description} {' '.join(e.source.tags)}".lower():
                continue
            out.append(e)
        return out

    # --- changes -----------------------------------------------------------------------------------------------------
    def select(self, source_id: str, accept_terms: bool = False) -> None:
        e = self.get(source_id)
        if e.custom:
            return
        if not self.acceptances.accepted(e.source):
            if not accept_terms:
                raise NeedsAcceptance(e.source)
            self.acceptances.accept(e.source)
        e.selected = True

    def deselect(self, source_id: str) -> None:
        e = self.get(source_id)
        if not e.custom:
            e.selected = False

    def toggle(self, source_id: str) -> None:
        """Flip a source; raises NeedsAcceptance when turning on restricted terms not yet accepted."""
        e = self.get(source_id)
        if e.selected:
            self.deselect(source_id)
        else:
            self.select(source_id)

    def select_many(self, entries: Iterable[Entry]) -> list[Entry]:
        """Select every entry that needs no acceptance; return the restricted ones that were skipped."""
        skipped = []
        for e in entries:
            try:
                self.select(e.id)
            except NeedsAcceptance:
                skipped.append(e)
        return skipped

    def pending(self) -> tuple[list[Entry], list[Entry]]:
        to_enable = [e for e in self.entries if e.selected and not e.enabled and not e.custom]
        to_disable = [e for e in self.entries if e.enabled and not e.selected and not e.custom]
        return to_enable, to_disable

    def apply(self) -> tuple[list[Entry], list[Entry]]:
        to_enable, to_disable = self.pending()
        for e in to_enable:
            self.registry.upsert(e.source)
            e.enabled = True
        for e in to_disable:
            self.registry.remove(e.id)
            e.enabled = False
        return to_enable, to_disable


def enable_open_on_first_run(registry: Registry) -> int:
    """Give a brand-new registry every OPEN source, so a fresh install can answer something. Returns how many."""
    if not registry.untouched:
        return 0
    sel = Selection(registry)
    sel.select_many(sel.filter(level="open"))
    return len(sel.apply()[0])


class DisabledFinder:
    """Finds bundled sources that are switched off but fit a question better than anything enabled."""

    def __init__(self, registry: Registry):
        self.registry = registry
        self._bundled: list[Source] | None = None
        self._version: object = None

    def search(self, question: str, limit: int = 3) -> list[dict]:
        if self._bundled is None:
            self._bundled = catalog.all_bundled()
        if self._version != self.registry.version:
            # Enabled and disabled sources share one index: BM25 scores from separate indexes can't be compared.
            self._version = self.registry.version
            enabled = self.registry.all()
            self._enabled_ids = {s.id for s in enabled}
            everything = Registry(":memory:")
            for s in [*self._bundled, *enabled]:
                everything.upsert(s)
            self._router = Router(everything, use_embeddings=False)
        out: dict[str, dict] = {}
        for m in self._router.search(question, 20):
            s = m.source
            if s.id in self._enabled_ids:
                break  # an enabled source fits at least as well as the rest
            if s.id not in out:
                flag = " --accept-terms" if s.terms.level == "restricted" else ""
                out[s.id] = {"source": s.id, "name": s.name, "summary": m.endpoint.summary, "terms": s.terms.level,
                             "restrictions": s.terms.restrictions,
                             "enable_with": f"nectre-gate sources enable {s.id}{flag}"}
        return list(out.values())[:limit]


def describe_terms(source: Source) -> list[str]:
    """Plain-text lines describing what enabling a source means. Used by the CLI and the terminal client."""
    t = source.terms
    lines = [f"Terms: {LEVEL_LABEL[t.level]}: {LEVEL_MEANING[t.level]}", f"Commercial use: {commercial_label(source)}"]
    for r in t.restrictions:
        lines.append(f"Restriction: {r}")
    if t.attribution:
        lines.append(f"Attribution: {t.attribution}")
    if t.rate_limit:
        lines.append(f"Rate limit: {t.rate_limit}")
    lines.append(f"Licence: {source.licence}")
    if t.url:
        lines.append(f"Terms page: {t.url}")
    return lines
