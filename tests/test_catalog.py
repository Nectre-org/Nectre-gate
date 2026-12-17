"""Quality bar for the bundled connector catalog (offline; live calls are `nectre-gate check`)."""

from pathlib import Path

import pytest
import yaml

from nectregate import catalog
from nectregate.cli import run_eval
from nectregate.registry import Registry
from nectregate.router import Router

EVALS = Path(__file__).resolve().parent.parent / "evals" / "catalog"


def test_catalog_manifests_load_and_meet_the_bar():
    sources = catalog.load()
    assert sources, "catalog is empty"
    for s in sources:
        assert s.licence and s.licence != "unknown", f"{s.id}: licence missing"
        assert s.homepage, f"{s.id}: homepage missing"
        assert s.auth.type == "none", f"{s.id}: catalog connectors must be keyless"
        for ep in s.endpoints:
            key = f"{s.id}.{ep.id}"
            assert len(ep.examples) >= 2, f"{key}: needs at least two example questions"
            assert ep.sample_params is not None, f"{key}: needs sample_params for `nectre-gate check`"
            known = {p.name for p in ep.params}
            assert set(ep.sample_params) <= known, f"{key}: sample_params has unknown keys"
            missing = {p.name for p in ep.params if p.required and p.default is None} - set(ep.sample_params)
            assert not missing, f"{key}: sample_params lacks required {missing}"


def test_ids_are_unique_across_all_bundles():
    ids = [s.id for s in catalog.all_bundled()]
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, f"duplicate source ids: {dupes}"


@pytest.fixture(scope="module")
def full_router(tmp_path_factory):
    reg = Registry(tmp_path_factory.mktemp("cat") / "all.db")
    for s in catalog.all_bundled():
        reg.upsert(s)
    return reg, Router(reg)


@pytest.mark.parametrize("category", catalog.categories())
def test_category_routing(category, full_router):
    """Held-out questions must find their endpoint in the top 3 with the whole catalog loaded."""
    path = EVALS / f"{category}.yaml"
    assert path.exists(), f"add held-out routing questions in {path}"
    reg, router = full_router
    endpoints = {f"{s.id}.{e.id}" for s in catalog.load(category) for e in s.endpoints}
    expects = {c["expect"] for c in yaml.safe_load(path.read_text(encoding="utf-8"))}
    assert expects == endpoints, f"every endpoint needs a held-out question; missing {endpoints - expects}, extra {expects - endpoints}"
    result = run_eval(reg, str(path), router)
    assert result["top3"] >= 0.8, result["misses"]


def test_check_reports_pass_empty_and_error():
    from nectregate.executor import CallError
    from nectregate.models import Envelope

    def envelope(data, status=200):
        return Envelope(source={}, endpoint="x", request={}, retrieved_at="t", as_of="t", as_of_basis="retrieved_at",
                        status=status, data=data)

    class Stub:
        def call(self, key, params):
            if key.endswith("public_holidays"):
                return envelope([{"date": "2026-01-01"}])
            if key.endswith("next_holidays"):
                return envelope([])
            raise CallError("request to Nager.Date failed: ReadTimeout")

    rows = {r["endpoint"]: r for r in catalog.check([s for s in catalog.load("open-data") if s.id == "nager-date"], executor=Stub())}
    assert rows["nager-date.public_holidays"]["ok"] and rows["nager-date.public_holidays"]["items"] == 1
    assert not rows["nager-date.next_holidays"]["ok"] and rows["nager-date.next_holidays"]["note"] == "empty response"
    assert "ReadTimeout" in rows["nager-date.long_weekends"]["note"]
