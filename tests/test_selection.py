"""Choosing sources with their terms in view: selection logic, the terminal client's key handling, and the CLI."""

import pytest
import yaml
from pydantic import ValidationError

from nectregate import catalog
from nectregate.cli import main
from nectregate.models import Source, Terms
from nectregate.registry import Registry
from nectregate.selection import Acceptances, NeedsAcceptance, Selection, describe_terms, terms_hash
from nectregate.tui import SelectorApp


def src(sid, level="open", restrictions=(), **terms):
    return Source.model_validate({
        "id": sid, "name": sid.title(), "description": f"{sid} data", "base_url": "https://example.org", "licence": "CC0",
        "terms": {"level": level, "restrictions": list(restrictions), **terms},
        "endpoints": [{"id": "get", "path": "/x", "summary": "x"}],
    })


BUNDLE = [("finance", src("opendata")), ("finance", src("withterms", "conditions", attribution="Credit X")),
          ("crypto", src("nc", "restricted", ["Non-commercial use only"], commercial_use=False))]


@pytest.fixture
def reg(tmp_path):
    return Registry(tmp_path / "r.db")


def selection(reg):
    return Selection(reg, bundled=BUNDLE)


# --- terms model ---------------------------------------------------------------------------------------------------------

def test_restricted_terms_must_say_why():
    with pytest.raises(ValidationError):
        Terms(level="restricted")
    assert Terms(level="restricted", restrictions=["research only"]).level == "restricted"


def test_every_bundled_manifest_declares_terms_explicitly():
    paths = list(catalog.manifest_paths()) + [p for d in catalog.BUNDLES.values() for p in d.glob("*.yaml")]
    missing = [p.name for p in paths if "terms" not in yaml.safe_load(p.read_text(encoding="utf-8"))]
    assert not missing, f"add a terms: block to {missing}"


def test_open_meteo_is_flagged_non_commercial():
    by_id = {s.id: s for s in catalog.all_bundled()}
    for sid in ("open-meteo", "open-meteo-ensemble", "open-meteo-historical-forecast", "open-meteo-air-quality"):
        assert by_id[sid].terms.level == "restricted" and by_id[sid].terms.commercial_use is False


def test_describe_terms_lines():
    lines = describe_terms(BUNDLE[2][1])
    assert lines[0].startswith("Terms: RESTRICTED")
    assert "Commercial use: not allowed" in lines and "Restriction: Non-commercial use only" in lines


# --- selection logic -----------------------------------------------------------------------------------------------------

def test_restricted_needs_acceptance_then_persists(reg, tmp_path):
    sel = selection(reg)
    with pytest.raises(NeedsAcceptance):
        sel.select("nc")
    sel.select("nc", accept_terms=True)
    sel.select("opendata")
    on, off = sel.apply()
    assert {e.id for e in on} == {"nc", "opendata"} and off == []
    assert {s.id for s in reg.all()} == {"nc", "opendata"}
    # a new session remembers the acceptance and the enabled state
    again = selection(reg)
    assert again.get("nc").enabled and again.acceptances.accepted(again.get("nc").source)
    assert (tmp_path / "terms-accepted.json").exists()


def test_changed_terms_ask_again(reg):
    acc = Acceptances.for_registry(reg)
    old = src("nc", "restricted", ["Non-commercial use only"])
    acc.accept(old)
    new = src("nc", "restricted", ["Non-commercial use only", "No redistribution"])
    assert terms_hash(old) != terms_hash(new)
    assert acc.accepted(old) and not acc.accepted(new)


def test_select_many_skips_restricted_and_deselect_removes(reg):
    sel = selection(reg)
    skipped = sel.select_many(sel.entries)
    assert [e.id for e in skipped] == ["nc"]
    sel.apply()
    sel.deselect("opendata")
    _, off = sel.apply()
    assert [e.id for e in off] == ["opendata"] and {s.id for s in reg.all()} == {"withterms"}


def test_hand_added_sources_are_shown_but_not_managed(reg):
    reg.upsert(src("mine"))
    sel = selection(reg)
    e = sel.get("mine")
    assert e.custom and e.category == "custom"
    sel.deselect("mine")
    sel.apply()
    assert "mine" in {s.id for s in reg.all()}


# --- terminal client key handling ----------------------------------------------------------------------------------------

def press(app, *keys):
    for k in keys:
        app.handle_key(k)


def test_client_toggle_and_restricted_prompt(reg):
    app = SelectorApp(selection(reg))
    assert [e.id for e in app.rows()] == ["opendata", "withterms", "nc"]
    press(app, " ")
    assert app.selection.get("opendata").selected
    press(app, "j", "j", " ")  # restricted: opens the terms screen instead of turning on
    assert app.modal and app.modal.kind == "accept"
    assert any("Non-commercial use only" in ln for ln in app.modal.lines)
    press(app, "n")  # anything but y cancels
    assert not app.selection.get("nc").selected and app.modal is None
    press(app, " ", "y")
    assert app.selection.get("nc").selected and app.accepted_now == ["nc"]


def test_client_bulk_filters_and_save(reg):
    app = SelectorApp(selection(reg))
    press(app, "o")  # every OPEN source in the current group (finance)
    assert [e.id for e in app.selection.entries if e.selected] == ["opendata"]
    press(app, "3")
    assert [e.id for e in app.rows()] == ["nc"]
    press(app, "0", "/", "t", "e", "r", "m", "ENTER")
    assert [e.id for e in app.rows()] == ["withterms"]
    press(app, "ESC")  # not typing any more: ESC means quit, and there are unsaved changes
    assert app.modal.kind == "confirm_quit"
    press(app, "n", "s")
    assert app.modal.kind == "confirm_save" and any("opendata" in ln for ln in app.modal.lines)
    press(app, "y")
    assert app.done and {s.id for s in reg.all()} == {"opendata"}


def test_client_save_with_no_changes_is_a_message(reg):
    app = SelectorApp(selection(reg))
    press(app, "s")
    assert app.modal.kind == "message"
    press(app, "y")
    assert not app.done and app.saved is None


# --- CLI -----------------------------------------------------------------------------------------------------------------

def test_load_catalog_skips_restricted_without_acceptance(tmp_path, capsys):
    db = str(tmp_path / "c.db")
    main(["--db", db, "load-catalog", "--category", "crypto"])
    out = capsys.readouterr().out
    ids = {s.id for s in Registry(db).all()}
    assert "kraken-spot" in ids and "defillama" not in ids
    assert "Skipped 6 sources with RESTRICTED terms" in out
    main(["--db", db, "sources", "enable", "defillama", "--accept-terms"])
    assert "defillama" in {s.id for s in Registry(db).all()}


def test_sources_info_list_disable(tmp_path, capsys):
    db = str(tmp_path / "c.db")
    main(["--db", db, "sources", "enable", "--category", "geo"])
    main(["--db", db, "sources", "info", "postcodes-io"])
    info = capsys.readouterr().out
    assert "ENABLED" in info and "Attribution:" in info
    main(["--db", db, "sources", "disable", "postcodes-io"])
    assert "disabled postcodes-io" in capsys.readouterr().out
    main(["--db", db, "sources", "list", "--enabled"])
    listing = capsys.readouterr().out
    assert "postcodes-io" not in listing and "photon-komoot" in listing
    with pytest.raises(SystemExit):
        main(["--db", db, "sources", "info", "no-such-source"])
