"""Offline tests for the deterministic weather router and the per-provider parsers it uses.

Fixtures in tests/fixtures/weather/ are real gateway envelopes recorded for KNYC (Central Park) on 2026-12-10/11.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import asyncio

import pytest

from nectregate.executor import CallError
from nectregate.server import build_server
from nectregate.models import Envelope
from nectregate.weather import normalize as N, route
from nectregate.weather.stations import get_station

FIX = Path(__file__).parent / "fixtures" / "weather"
NYC = get_station("nyc")


def env(name: str) -> Envelope:
    return Envelope.model_validate(json.loads((FIX / f"{name}.json").read_text(encoding="utf-8")))


def by(values, metric, definition):
    return {v.source: v.value for v in values if v.metric == metric and v.definition == definition}


# --- METAR remark parsing ----------------------------------------------------------------------------------------------

def test_metar_remark_groups():
    raw = "KNYC 091751Z AUTO VRB03KT 10SM CLR 11/M03 A3011 RMK AO2 SLP187 T01061028 10106 20033 58013"
    assert N.tgroup_c(raw) == 10.6
    assert N.body_temp_c(raw) == 11
    assert N.six_hour_extremes_c(raw) == (10.6, 3.3)
    assert N.tgroup_c("KNYC 091751Z 01/M01 RMK AO2 T10061011") == -0.6
    assert N.body_temp_c("KXXX 091751Z M05/M10 A3011") == -5


def test_half_up_rounding_matches_settlement():
    assert N.round_half_up(N.c_to_f(10.6)) == 51  # 51.08
    assert N.round_half_up(0.5) == 1 and N.round_half_up(-0.5) == 0
    assert N.round_half_up(N.c_to_f(-0.6)) == 31  # 30.92


# --- one parser per source, on recorded data ---------------------------------------------------------------------------

def test_climate_report_sources_agree_on_recorded_day():
    cli = N.parse_iem_cli(env("iem_cli").data, NYC, {"2026-12-09"})
    daily = N.parse_iem_daily(env("iem_daily").data, NYC)
    assert by(cli, "high", "climate_report") == {"iem.cli": 51}
    assert by(cli, "low", "climate_report") == {"iem.cli": 38}
    assert by(daily, "high", "climate_report") == {"iem.daily_summary": 51}
    assert all(v.definition == "climate_report" and v.unit == "F" for v in cli + daily)


def test_ghcnd_parses_padded_strings():
    vals = N.parse_ghcnd(env("ghcnd").data, NYC, {"2026-12-02"})
    assert by(vals, "high", "climate_report") == {"ncei-ghcnd.daily": 49}
    assert by(vals, "low", "climate_report") == {"ncei-ghcnd.daily": 37}


def test_obhistory_splits_routine_from_all_observations():
    vals, missing = N.parse_iem_obhistory(env("iem_obhistory").data, NYC, "2026-12-09")
    assert missing == []
    assert by(vals, "high", "hourly_routine_max") == {"iem.obhistory": 51}
    assert by(vals, "low", "hourly_routine_max") == {"iem.obhistory": 39}
    # The 6-hour minimum group (20033 = 3.3 C at 12:51 local) catches the 07:29 low between hourly reports,
    # which is why the climate report says 38 and the settlement value is 39.
    assert by(vals, "low", "all_obs_max") == {"iem.obhistory": 38}


def test_model_and_forecast_parsers():
    grid = N.parse_om_daily(env("om_hist").data, NYC, {"2026-12-09"}, "open-meteo-historical-forecast")
    assert by(grid, "high", "grid_model") == {"open-meteo-historical-forecast": 52.5}
    ens = N.parse_om_ensemble(env("om_ens").data, NYC, {"2026-12-11"})
    assert set(by(ens, "high", "ensemble_mean")) == {
        "open-meteo-ensemble/ecmwf_ifs025_ensemble", "open-meteo-ensemble/icon_seamless_eps", "open-meteo-ensemble/ncep_gefs025"}
    nws = N.parse_nws_forecast(env("nws_forecast").data, NYC, {"2026-12-11"})
    assert by(nws, "high", "point_forecast") == {"nws.forecast": 50}
    assert by(nws, "low", "point_forecast") == {"nws.forecast": 42}  # the night starting Dec 10 -> low of Dec 11


def test_mos_pairs_n_x_with_ftime():
    # n_x alternates: [12-11 12Z]=41 (min), [12-12 00Z]=50 (max), [12-12 12Z]=40, [12-13 00Z]=48
    vals = N.parse_mos(env("iem_mos").data, NYC, {"2026-12-11", "2026-12-12"})
    got = {(v.local_date, v.metric): v.value for v in vals}
    assert got == {("2026-12-11", "low"): 41, ("2026-12-11", "high"): 50, ("2026-12-12", "low"): 40, ("2026-12-12", "high"): 48}


# --- report classification (synthetic) ---------------------------------------------------------------------------------

def _obhistory_day(extra: list[dict]) -> dict:
    """A full KNYC day of routine :51 reports at 10.0 C, plus extra rows. 2026-12-09 local = 05:51Z..04:51Z next day."""
    rows = []
    for h in range(24):
        utc = datetime(2026, 12, 9, 5, 51, tzinfo=timezone.utc).timestamp() + h * 3600
        t = datetime.fromtimestamp(utc, timezone.utc)
        rows.append({"utc_valid": t.strftime("%Y-%m-%dT%H:%MZ"),
                     "raw": f"KNYC {t:%d%H%M}Z AUTO 10SM CLR 10/00 A3010 RMK AO2 SLP186 T01000000"})
    return {"data": sorted(rows + extra, key=lambda r: r["utc_valid"])}


def test_speci_counts_for_all_obs_but_not_settlement():
    speci = {"utc_valid": "2026-12-09T18:20Z", "raw": "KNYC 091820Z AUTO 10SM CLR 13/00 A3010 RMK AO2 T01330000"}
    vals, _ = N.parse_iem_obhistory(_obhistory_day([speci]), NYC, "2026-12-09")
    assert by(vals, "high", "hourly_routine_max") == {"iem.obhistory": 50}
    assert by(vals, "high", "all_obs_max") == {"iem.obhistory": 56}  # 13.3 C


def test_madis_five_minute_records_are_ignored():
    hf = [{"utc_valid": f"2026-12-09T{h:02d}:{m:02d}Z", "raw": f"KNYC 09{h:02d}{m:02d}Z AUTO 20/10 A3009 RMK T02000100 MADISHF"}
          for h in range(6, 23) for m in range(0, 60, 5)]
    vals, _ = N.parse_iem_obhistory(_obhistory_day(hf), NYC, "2026-12-09")
    assert by(vals, "high", "hourly_routine_max") == {"iem.obhistory": 50}
    assert by(vals, "high", "all_obs_max") == {"iem.obhistory": 50}


def test_contradictory_report_is_excluded_and_reported():
    bad = {"utc_valid": "2026-12-09T15:51Z", "raw": "KNYC 091551Z 10/09 A5959 RMK SLP021 T02000089"}
    day = _obhistory_day([])
    day["data"] = [r for r in day["data"] if r["utc_valid"] != "2026-12-09T15:51Z"] + [bad]
    vals, missing = N.parse_iem_obhistory(day, NYC, "2026-12-09")
    assert by(vals, "high", "hourly_routine_max") == {"iem.obhistory": 50}
    assert len(missing) == 1 and "suspect report" in missing[0].reason


def test_partial_day_is_reported_missing():
    day = _obhistory_day([])
    day["data"] = day["data"][:12]  # only the first half of the local day
    vals, missing = N.parse_iem_obhistory(day, NYC, "2026-12-09")
    assert vals == [] and "cover" in missing[0].reason


# --- routing rules (pure, no network) ----------------------------------------------------------------------------------

NOW = datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc)  # 19:30 on 10 Dec in New York


def endpoints(p):
    return [s.endpoint for s in p.steps]


def test_past_day_defaults_to_official_record():
    p = route.plan("high", "lga", "2026-12-09", now=NOW)
    assert p.basis == "official"
    assert endpoints(p) == ["iem.cli", "iem.daily_summary", "ncei-ghcnd.daily"]
    assert {s.definition for s in p.steps} == {"climate_report"}


def test_settlement_uses_metar_while_in_window_then_archive():
    recent = route.plan("high", "KLGA", "2026-12-09", "settlement", now=NOW)
    assert endpoints(recent) == ["aviationweather.metar", "iem.obhistory"]
    assert recent.steps[0].params == {"ids": "KLGA", "hours": 45}  # back to local midnight on 9 Dec
    old = route.plan("high", "KLGA", "2026-12-03", "settlement", now=NOW)
    assert endpoints(old) == ["iem.obhistory"]


def test_today_is_observed_so_far():
    p = route.plan("low", "lga", now=NOW)
    assert (p.date, p.basis, p.in_progress) == ("2026-12-10", "settlement", True)
    assert "in progress" in p.notes[0]


def test_forecast_chain_depends_on_lead_time():
    assert endpoints(route.plan("high", "lga", "2026-12-11", now=NOW)) == ["nws.forecast", "iem.mos", "open-meteo-ensemble.forecast"]
    assert endpoints(route.plan("high", "lga", "2026-12-15", now=NOW)) == ["nws.forecast", "open-meteo-ensemble.forecast"]
    assert endpoints(route.plan("high", "lga", "2026-12-20", now=NOW)) == ["open-meteo-ensemble.forecast"]
    with pytest.raises(route.RouteError):
        route.plan("high", "lga", "2026-12-31", now=NOW)


def test_places_outside_the_station_list():
    obs = route.plan("high", "EGLC", "2026-12-10", tz="Europe/London", now=NOW)
    assert (obs.basis, endpoints(obs)) == ("settlement", ["aviationweather.metar"])  # no official source routed abroad
    fc = route.plan("high", "EGLC", "2026-12-12", tz="Europe/London", latitude=51.5, longitude=0.05, unit="C", now=NOW)
    assert endpoints(fc) == ["open-meteo-ensemble.forecast"]
    assert fc.steps[0].params["temperature_unit"] == "celsius"
    past_fc = route.plan("high", "51.5,0.05", "2026-12-05", "forecast", tz="Europe/London", now=NOW)
    assert endpoints(past_fc) == ["open-meteo-historical-forecast.forecast"]
    with pytest.raises(route.RouteError, match="coordinates"):
        route.plan("high", "EGLC", "2026-12-05", "forecast", now=NOW)
    with pytest.raises(route.RouteError, match="US settlement"):
        route.plan("high", "EGLC", "2026-12-05", "official", now=NOW)


@pytest.mark.parametrize("kwargs", [
    {"metric": "mean", "location": "lga"},
    {"metric": "high", "location": "lga", "unit": "K"},
    {"metric": "high", "location": "lga", "day": "12/09/2026"},
    {"metric": "high", "location": "nowhere"},
    {"metric": "high", "location": "lga", "day": "2026-12-10", "basis": "official"},  # today has no official value yet
    {"metric": "high", "location": "lga", "day": "2026-12-12", "basis": "settlement"},
])
def test_unroutable_requests_raise(kwargs):
    day = kwargs.pop("day", None)
    with pytest.raises(route.RouteError):
        route.plan(day=day, now=NOW, **kwargs)


def test_routing_is_deterministic():
    a = route.plan("high", "lga", "2026-12-11", now=NOW).to_dict()
    b = route.plan("high", "lga", "2026-12-11", now=NOW).to_dict()
    assert a == b


# --- execution and fallback (recorded data, no network) ----------------------------------------------------------------

class FakeExecutor:
    FILES = {"iem.cli": "iem_cli", "iem.daily_summary": "iem_daily", "iem.obhistory": "iem_obhistory",
             "aviationweather.metar": "metar", "ncei-ghcnd.daily": "ghcnd",
             "open-meteo-historical-forecast.forecast": "om_hist", "open-meteo-ensemble.forecast": "om_ens",
             "nws.points": "nws_points", "nws.forecast": "nws_forecast", "iem.mos": "iem_mos"}

    def __init__(self, failing=()):
        self.failing = set(failing)
        self.calls: list[str] = []

    def call(self, key, params):
        self.calls.append(key)
        if key in self.failing:
            raise CallError("request to upstream failed: ReadTimeout")
        return env(self.FILES[key])


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(N, "_sleep", lambda s: None)


def run(ex, *args, **kw):
    return route.get_weather(*args, executor=ex, now=NOW, **kw)


def test_official_answer_with_provenance():
    r = run(FakeExecutor(), "high", "nyc", "2026-12-09")
    assert (r["value"], r["provider"], r["definition"]) == (51, "iem.cli", "climate_report")
    assert r["source"]["id"] == "iem" and r["attempts"] == [{"endpoint": "iem.cli", "outcome": "answered"}]


def test_falls_back_in_order_after_retry():
    ex = FakeExecutor(failing={"iem.cli"})
    r = run(ex, "high", "nyc", "2026-12-09")
    assert (r["value"], r["provider"]) == (51, "iem.daily_summary")
    assert ex.calls[:2] == ["iem.cli", "iem.cli"]  # one retry before moving on
    assert r["attempts"][0]["outcome"].startswith("failed")


def test_settlement_skips_provider_without_the_day():
    r = run(FakeExecutor(), "low", "nyc", "2026-12-09", "settlement")
    # the recorded METARs only span 10 Dec, so the archive answers; 39 (hourly) not 38 (climate)
    assert (r["value"], r["provider"]) == (39, "iem.obhistory")
    assert r["attempts"][0]["endpoint"] == "aviationweather.metar" and "no value" in r["attempts"][0]["outcome"]


def test_forecast_two_stage_nws_then_fallbacks():
    assert run(FakeExecutor(), "high", "nyc", "2026-12-11")["provider"] == "nws.forecast"
    r = run(FakeExecutor(failing={"nws.points"}), "high", "nyc", "2026-12-11")
    assert (r["value"], r["provider"]) == (50, "iem.mos")
    r = run(FakeExecutor(failing={"nws.points", "iem.mos"}), "high", "nyc", "2026-12-11")
    assert r["provider"] == "open-meteo-ensemble.forecast" and len(r["per_model"]) == 3
    assert r["value"] == round(sum(r["per_model"].values()) / 3, 1)


def test_unit_conversion_and_total_failure():
    r = run(FakeExecutor(), "high", "nyc", "2026-12-09", unit="C")
    assert r["value"] == 10.6 and "Converted from °F." in r["notes"]
    dead = FakeExecutor(failing=set(FakeExecutor.FILES))
    r = run(dead, "high", "nyc", "2026-12-09")
    assert r["value"] is None and len(r["attempts"]) == 3 and "error" in r


def test_get_weather_mcp_tool(demo_registry):
    server = build_server(demo_registry, weather_executor=FakeExecutor())
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "get_weather" in names
    out = asyncio.run(server.call_tool("get_weather", {"metric": "high", "location": "nyc", "date": "2026-12-09"})).structured_content
    assert out["value"] == 51 and out["provider"] == "iem.cli"


def test_restricted_weather_source_skipped_until_accepted(tmp_path):
    from nectregate.registry import Registry
    from nectregate.selection import Acceptances

    acc = Acceptances.for_registry(Registry(tmp_path / "r.db"))
    ex = route.weather_executor(acc)  # nothing accepted: Open-Meteo sources left out
    p = route.plan("high", "EGLC", "2026-12-12", tz="Europe/London", latitude=51.5, longitude=0.05, now=NOW)
    r = route.execute(ex, p)
    assert r["value"] is None
    assert r["attempts"][0]["outcome"].startswith("skipped: open-meteo-ensemble has restricted terms")
    assert "--accept-terms" in r["attempts"][0]["outcome"]
