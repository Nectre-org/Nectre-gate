import httpx
import respx

from nectregate.cli import WEATHER_DIR, run_eval
from nectregate.executor import Executor
from nectregate.importers import import_source
from nectregate.models import Endpoint, Source
from nectregate.registry import Registry
from nectregate.router import Router
from nectregate.weather import ensemble
from nectregate.weather.stations import STATIONS, get_station

NO_DNS = lambda host: ["93.184.216.34"]  # noqa: E731


def _weather_registry(tmp_path) -> Registry:
    reg = Registry(tmp_path / "w.db")
    for f in sorted(WEATHER_DIR.glob("*.yaml")):
        reg.upsert(import_source(str(f)))
    return reg


def test_weather_manifests_load(tmp_path):
    reg = _weather_registry(tmp_path)
    ids = {s.id for s in reg.all()}
    assert ids == {"open-meteo-ensemble", "open-meteo-historical-forecast", "nws", "iem", "aviationweather", "ncei-ghcnd"}
    assert all(s.auth.type == "none" for s in reg.all())  # every bundled weather source is keyless


def test_weather_routing_eval(tmp_path):
    reg = _weather_registry(tmp_path)
    result = run_eval(reg, "evals/weather_routing.yaml", Router(reg))
    assert result["top3"] >= 0.9, result["misses"]


def test_iem_cli_year_is_not_cut_at_25_rows(tmp_path):
    reg = _weather_registry(tmp_path)
    rows = [{"valid": f"2026-01-{d:02d}", "high": 40 + d, "extra": "x"} for d in range(1, 29)] * 10
    with respx.mock:
        respx.get("https://mesonet.agron.iastate.edu/json/cli.py").mock(
            return_value=httpx.Response(200, json={"results": rows})
        )
        env = Executor(reg, resolver=NO_DNS).call("iem.cli", {"station": "KNYC", "year": 2026})
    assert len(env.data["results"]) == 280 and not env.truncated
    assert "extra" not in env.data["results"][0]


def test_endpoint_caps_have_hard_limits():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Endpoint(id="x", path="/x", summary="x", max_items=10**6)


def test_ncei_url_has_no_trailing_slash(tmp_path):
    reg = _weather_registry(tmp_path)
    with respx.mock:
        route = respx.get("https://www.ncei.noaa.gov/access/services/data/v1").mock(
            return_value=httpx.Response(200, json=[{"DATE": "2026-11-20", "TMAX": "68"}])
        )
        Executor(reg, resolver=NO_DNS).call(
            "ncei-ghcnd.daily", {"stations": "USW00094728", "startDate": "2026-11-20", "endDate": "2026-11-20"}
        )
    assert route.called


def _payload():
    daily = {"time": ["2026-11-30", "2026-12-01"]}
    gefs = [50, 51, 52, 53]
    daily["temperature_2m_max_ncep_gefs025"] = [gefs[0], 60]
    for i, v in enumerate(gefs[1:], 1):
        daily[f"temperature_2m_max_member{i:02d}_ncep_gefs025"] = [v, 60]
    for i, v in enumerate([48, 52], 1):  # a second model with two members
        daily[f"temperature_2m_max_member{i:02d}_icon_seamless_eps"] = [v, 60]
    daily["temperature_2m_min_ncep_gefs025"] = [30, 30]  # different variable must not leak in
    return {"daily": daily}


def test_members_grouped_per_model():
    got = ensemble.members_by_model(_payload(), "temperature_2m_max", "2026-11-30")
    assert sorted(got) == ["icon_seamless_eps", "ncep_gefs025"]
    assert sorted(got["ncep_gefs025"]) == [50, 51, 52, 53]


def test_bracket_odds_blend_weights_models_equally():
    out = ensemble.bracket_odds(_payload(), "temperature_2m_max", "2026-11-30", [52])
    assert out["models"]["ncep_gefs025"]["p_at_or_above"]["52"] == 0.5
    assert out["models"]["icon_seamless_eps"]["p_at_or_above"]["52"] == 0.5
    assert out["blend_p_at_or_above"]["52"] == 0.5
    assert out["models"]["ncep_gefs025"]["histogram"] == {50: 1, 51: 1, 52: 1, 53: 1}


def test_stations_lookup():
    assert get_station("KNYC").key == "nyc"
    assert get_station("MDW").icao == "KMDW"
    assert all(s.iem_id == s.icao[1:] for s in STATIONS.values())
