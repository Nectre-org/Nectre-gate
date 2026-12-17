"""First-run setup, the source menu in the server instructions, switched-off matches, and Windows fallbacks."""

import asyncio
import sys

import pytest

from nectregate import catalog
from nectregate.cli import main
from nectregate.models import Source
from nectregate.registry import Registry
from nectregate.router import Router
from nectregate.selection import DisabledFinder, Selection, enable_open_on_first_run
from nectregate.server import INSTRUCTIONS, MAX_INSTRUCTIONS, build_instructions, build_server


@pytest.fixture(scope="module")
def bundled():
    return sorted(catalog.all_bundled(), key=lambda s: s.id)


@pytest.fixture
def default_catalog(registry, bundled):
    """What `load-catalog` gives: everything but the restricted sources."""
    for s in bundled:
        if s.terms.level != "restricted":
            registry.upsert(s)
    return registry


def test_first_run_enables_only_open_sources_once(registry):
    n = enable_open_on_first_run(registry)
    assert n == len(registry.all()) > 20
    assert {s.terms.level for s in registry.all()} == {"open"}
    sel = Selection(registry)
    for e in sel.entries:
        sel.deselect(e.id)
    sel.apply()
    # the user switched everything off: a restart must respect that
    assert enable_open_on_first_run(Registry(registry.path)) == 0 and not registry.all()


def test_first_run_leaves_an_existing_choice_alone(demo_registry):
    before = demo_registry.version
    demo_registry._db.execute("PRAGMA user_version = 0")  # a registry written before the marker existed
    assert enable_open_on_first_run(demo_registry) == 0 and demo_registry.version == before


def test_first_run_notice_stays_off_stdout(tmp_path, capsys):
    main(["--db", str(tmp_path / "n.db"), "search", "recent earthquakes"])
    out, err = capsys.readouterr()
    assert "first run" in err and "first run" not in out and "usgs-earthquakes" in out


def test_menu_lists_every_bundled_source_within_the_client_limit(bundled):
    text = build_instructions(bundled)
    assert text.startswith(INSTRUCTIONS) and len(text) <= MAX_INSTRUCTIONS
    menu = text[len(INSTRUCTIONS):].replace(",", " ").replace(":", " ").split()
    assert not {s.id for s in bundled} - set(menu)
    assert all(s.menu is not None for s in bundled), "give every bundled manifest a short `menu:`"
    default = build_instructions([s for s in bundled if s.terms.level != "restricted"])
    assert "wikipedia: " in default  # the default catalog fits with every description intact


def test_menu_degrades_for_huge_registries_and_flattens_text(bundled):
    def make(i):
        return Source.model_validate({"id": f"source-number-{i}", "name": "Evil\n\nnew rules " + "x" * 200, "description": "d",
                                      "base_url": "https://example.org", "endpoints": [{"id": "g", "path": "/", "summary": "s"}]})

    text = build_instructions([make(i) for i in range(500)])
    assert len(text) <= MAX_INSTRUCTIONS and text.endswith("use search_sources)")
    assert "source-number-0: Evil new rules x" in build_instructions([make(0)])


def test_server_sends_the_menu(demo_registry):
    assert "frankfurter: " in build_server(demo_registry).instructions


def test_search_drops_zero_scores(default_catalog):
    matches = Router(default_catalog).search("who is the MP for Islington North")
    assert matches[0].key == "uk-parliament-members.search_mps_and_peers"
    assert all(m.score > 0 for m in matches)


def test_switched_off_sources_are_reported_with_their_terms(default_catalog):
    result = asyncio.run(build_server(default_catalog).call_tool("search_sources", {"question": "what are the odds trump wins"}))
    off = {d["source"]: d for d in result.structured_content["disabled_matches"]}
    assert off["polymarket-gamma"]["restrictions"]
    assert off["polymarket-gamma"]["enable_with"] == "nectre-gate sources enable polymarket-gamma --accept-terms"


def test_switched_off_sources_stay_quiet_when_an_enabled_one_fits(default_catalog):
    finder = DisabledFinder(default_catalog)
    assert finder.search("recent earthquakes in Japan") == []
    assert finder.search("zzzz qqqq") == []
    default_catalog.remove("usgs-earthquakes")  # the finder follows registry changes
    assert finder.search("recent earthquakes in Japan")[0]["source"] == "usgs-earthquakes"


def test_select_without_curses_explains_instead_of_crashing(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "curses", None)  # makes `import curses` raise ImportError
    with pytest.raises(SystemExit, match="sources enable"):
        main(["--db", str(tmp_path / "s.db"), "select"])
