"""Deterministic routing for daily temperature requests: pick the provider, call it, fall back in a fixed order.

The same request (metric, place, date, basis) at the same time always produces the same route. Rules:

  basis "auto" resolves to:
    past day   -> official   (US station)  |  settlement (elsewhere: no official climate source registered)
    today      -> settlement (value observed so far; the day is not over)
    future day -> forecast

  official    (past days, US stations)   iem.cli -> iem.daily_summary -> ncei-ghcnd.daily (lags ~8 days)
  settlement  (past days and today)      aviationweather.metar (last ~4 days) -> iem.obhistory (US stations)
  forecast    (today and future)         nws.forecast (US, <= 6 days) -> iem.mos (US, <= 3 days)
                                         -> open-meteo-ensemble (anywhere with coordinates, <= 15 days)
              (past days)                open-meteo-historical-forecast (what the model said for that day)

A fallback only ever uses a provider with the same definition as the request. The router never quietly swaps a
forecast in for an observation; when no provider fits, it says so.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..executor import Executor
from ..importers import import_source
from ..registry import Registry
from . import normalize as N
from .stations import STATIONS, Station

METRICS = ("high", "low")
BASES = ("auto", "official", "settlement", "forecast")
UNITS = ("F", "C")

METAR_MAX_HOURS = 96  # the gateway caps METAR lists at 100 rows
NWS_MAX_LEAD = 6
MOS_MAX_LEAD = 3
ENSEMBLE_MAX_LEAD = 15

DEFINITION = {"official": "climate_report", "settlement": "hourly_routine_max"}


class RouteError(ValueError):
    """The request cannot be routed (bad input, or no provider covers it)."""


@dataclass(frozen=True)
class Place:
    label: str
    tz: str
    icao: str | None = None
    lat: float | None = None
    lon: float | None = None
    station: Station | None = None  # set for known US settlement stations (IEM, NWS, MOS, GHCN coverage)

    def as_station(self) -> Station:
        """The parsers take a Station; build a minimal one for places outside the station list."""
        return self.station or Station(self.label, self.label, self.icao or "", "", "", "", self.lat or 0.0, self.lon or 0.0, self.tz, "")


@dataclass(frozen=True)
class Step:
    endpoint: str
    params: dict[str, Any]
    definition: str
    reason: str


@dataclass
class Plan:
    metric: str
    date: str
    basis: str
    unit: str
    place: Place
    steps: list[Step]
    notes: list[str] = field(default_factory=list)
    in_progress: bool = False  # today's observations: report the extreme so far

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric, "date": self.date, "basis": self.basis, "unit": self.unit, "location": self.place.label,
            "route": [{"endpoint": s.endpoint, "definition": s.definition, "reason": s.reason, "params": s.params} for s in self.steps],
            "notes": self.notes,
        }


def resolve_place(location: str, latitude: float | None = None, longitude: float | None = None, tz: str | None = None) -> Place:
    """A known station key/ICAO, any other ICAO (METAR only unless coordinates are given), or 'lat,lon'."""
    loc = (location or "").strip()
    if not loc:
        raise RouteError("location is required: a station key (lga), an ICAO code (KLGA, EGLC) or 'lat,lon'")
    for st in STATIONS.values():
        if loc.lower() in (st.key, st.icao.lower()):
            return Place(f"{st.icao} {st.name}", st.tz, st.icao, st.lat, st.lon, st)
    if "," in loc:
        try:
            lat, lon = (float(x) for x in loc.split(",", 1))
        except ValueError:
            raise RouteError(f"cannot read coordinates from {loc!r}; use 'lat,lon'") from None
        return Place(f"{lat:.4f},{lon:.4f}", tz or "UTC", None, lat, lon)
    if len(loc) == 4 and loc.isalnum():
        return Place(loc.upper(), tz or "UTC", loc.upper(), latitude, longitude)
    raise RouteError(f"unknown location {loc!r}; known stations: {', '.join(STATIONS)}")


def _hours_back_to(start_local: datetime, now: datetime) -> int:
    return math.ceil((now - start_local).total_seconds() / 3600) + 1


def plan(metric: str, location: str, day: str | None = None, basis: str = "auto", unit: str = "F", *,
         latitude: float | None = None, longitude: float | None = None, tz: str | None = None,
         now: datetime | None = None) -> Plan:
    """Build the route without calling anything. Pure and deterministic given `now`."""
    metric, basis, unit = metric.lower(), basis.lower(), unit.upper()
    if metric not in METRICS:
        raise RouteError(f"metric must be one of {METRICS}")
    if basis not in BASES:
        raise RouteError(f"basis must be one of {BASES}")
    if unit not in UNITS:
        raise RouteError(f"unit must be one of {UNITS}")
    place = resolve_place(location, latitude, longitude, tz)
    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(place.tz))
    today = now.date()
    try:
        d = date.fromisoformat(day) if day else today
    except ValueError:
        raise RouteError(f"date must be YYYY-MM-DD, got {day!r}") from None
    lead = (d - today).days
    notes: list[str] = []
    if place.tz == "UTC" and not place.station:
        notes.append("No time zone given for this place: days are UTC days. Pass a time zone for local days.")

    if basis == "auto":
        basis = "forecast" if lead > 0 else "settlement" if lead == 0 or not place.station else "official"
    us = place.station is not None
    has_coords = place.lat is not None and place.lon is not None
    om_unit = "fahrenheit" if unit == "F" else "celsius"
    steps: list[Step] = []

    if basis == "official":
        if lead >= 0:
            raise RouteError("no official daily value exists until the day is over; use basis 'settlement' for the value so far")
        if not us:
            raise RouteError("official climate reports are only routed for US settlement stations; use basis 'settlement'")
        st = place.station
        steps += [
            Step("iem.cli", {"station": st.icao, "year": d.year}, "climate_report", "NWS daily climate report (CLI): the official record"),
            Step("iem.daily_summary", {"station": st.iem_id, "network": st.iem_network, "date": d.isoformat()}, "climate_report",
                 "IEM daily summary, built from the same climate data, if the CLI is unavailable"),
            Step("ncei-ghcnd.daily", {"stations": st.ghcn, "startDate": d.isoformat(), "endDate": d.isoformat()}, "climate_report",
                 "NCEI GHCN-Daily archive (published ~8 days late)"),
        ]

    elif basis == "settlement":
        if lead > 0:
            raise RouteError("that day has not started; use basis 'forecast'")
        if lead == 0:
            notes.append("The day is still in progress: the value is the extreme observed so far, not the final one.")
        start = datetime.combine(d, datetime.min.time(), ZoneInfo(place.tz))
        hours = _hours_back_to(start, now)
        if place.icao and hours <= METAR_MAX_HOURS:
            steps.append(Step("aviationweather.metar", {"ids": place.icao, "hours": hours}, "hourly_routine_max",
                              "Routine hourly METAR T-groups: the value daily-temperature markets settle on"))
        if us:
            st = place.station
            steps.append(Step("iem.obhistory", {"station": st.iem_id, "network": st.iem_network, "date": d.isoformat()},
                              "hourly_routine_max", "IEM archive of the same METAR reports (any past date)"))
        if not steps:
            raise RouteError("no observation provider covers this place and date: METARs are only routed for the last "
                             f"{METAR_MAX_HOURS} hours, and the IEM archive only for US settlement stations")

    else:  # forecast
        if lead < 0:
            if not has_coords:
                raise RouteError("past forecasts need coordinates: pass 'lat,lon' or latitude/longitude")
            steps.append(Step("open-meteo-historical-forecast.forecast",
                              {"latitude": place.lat, "longitude": place.lon, "start_date": d.isoformat(), "end_date": d.isoformat(),
                               "timezone": place.tz if place.tz != "UTC" or place.station else "auto", "temperature_unit": om_unit},
                              "grid_model", "Archived model forecast for that day (grid cell, not the station)"))
        else:
            if us and lead <= NWS_MAX_LEAD:
                st = place.station
                steps.append(Step("nws.forecast", {"latitude": st.lat, "longitude": st.lon, "units": "us" if unit == "F" else "si"},
                                  "point_forecast", "NWS forecast for the station's grid point (forecaster-edited)"))
            if us and lead <= MOS_MAX_LEAD:
                steps.append(Step("iem.mos", {"station": place.station.icao, "runtime": N.last_mos_runtime(now), "model": "GFS"},
                                  "point_forecast", "GFS MOS: statistical guidance fitted to this station"))
            if has_coords and lead <= ENSEMBLE_MAX_LEAD:
                steps.append(Step("open-meteo-ensemble.forecast",
                                  {"latitude": place.lat, "longitude": place.lon, "timezone": place.tz if place.tz != "UTC" or place.station else "auto",
                                   "forecast_days": lead + 1, "models": "gfs025,ecmwf_ifs025,icon_seamless", "temperature_unit": om_unit},
                                  "ensemble_mean", "Mean of GFS, ECMWF and ICON ensembles, each family weighted equally"))
            if not steps:
                raise RouteError(f"no forecast provider covers this request (lead {lead} days; coordinates "
                                 f"{'given' if has_coords else 'missing'}; ensemble reaches {ENSEMBLE_MAX_LEAD} days)")

    return Plan(metric, d.isoformat(), basis, unit, place, steps, notes, in_progress=basis == "settlement" and lead == 0)


def _convert(value: float, from_unit: str, to_unit: str) -> float:
    if from_unit == to_unit:
        return value
    return round((value - 32) * 5 / 9, 1) if to_unit == "C" else round(value * 9 / 5 + 32, 1)


def _parse(step: Step, data: Any, p: Plan, as_of: str, retrieved_at: str) -> tuple[list[N.DailyValue], list[str]]:
    st, days, full_day = p.place.as_station(), {p.date}, not p.in_progress
    ep = step.endpoint
    if ep == "iem.cli":
        return N.parse_iem_cli(data, st, days, as_of, retrieved_at), []
    if ep == "iem.daily_summary":
        return N.parse_iem_daily(data, st, as_of, retrieved_at), []
    if ep == "ncei-ghcnd.daily":
        return N.parse_ghcnd(data, st, days, as_of, retrieved_at), []
    if ep == "iem.obhistory":
        vals, missing = N.parse_iem_obhistory(data, st, p.date, p.unit, as_of, retrieved_at, full_day=full_day)
        return vals, [m.reason for m in missing]
    if ep == "aviationweather.metar":
        vals, missing = N.parse_metar(data, st, days, p.unit, as_of, retrieved_at, full_day=full_day)
        return vals, [m.reason for m in missing]
    if ep == "nws.forecast":
        return N.parse_nws_forecast(data, st, days, as_of, retrieved_at), []
    if ep == "iem.mos":
        return N.parse_mos(data, st, days, as_of, retrieved_at), []
    if ep == "open-meteo-ensemble.forecast":
        return N.parse_om_ensemble(data, st, days, as_of, retrieved_at), []
    if ep == "open-meteo-historical-forecast.forecast":
        return N.parse_om_daily(data, st, days, "open-meteo-historical-forecast", as_of, retrieved_at), []
    raise RouteError(f"no parser for {ep}")


def execute(ex: Executor, p: Plan) -> dict[str, Any]:
    """Run the plan: first provider that yields a value wins. Every attempt is reported."""
    attempts: list[dict[str, Any]] = []
    notes = list(p.notes)
    for step in p.steps:
        why_not = _unavailable(ex, step.endpoint)
        if why_not:
            attempts.append({"endpoint": step.endpoint, "outcome": why_not})
            continue
        params = dict(step.params)
        if step.endpoint == "nws.forecast":  # two-stage: the station's grid point comes from nws.points
            pts, err = N._call(ex, "nws.points", {"latitude": params.pop("latitude"), "longitude": params.pop("longitude")})
            props = (pts.data or {}).get("properties") or {} if pts else {}
            if not props.get("gridId"):
                attempts.append({"endpoint": step.endpoint, "outcome": f"nws.points failed: {err or 'no grid point'}"})
                continue
            params.update(wfo=props["gridId"], x=props["gridX"], y=props["gridY"])
        env, err = N._call(ex, step.endpoint, params)
        if env is None:
            attempts.append({"endpoint": step.endpoint, "outcome": f"failed: {err}"})
            continue
        values, warnings = _parse(step, env.data, p, env.as_of, env.retrieved_at)
        notes += [w for w in warnings if w.startswith("suspect report")]
        hits = [v for v in values if v.local_date == p.date and v.metric == p.metric and v.definition == step.definition]
        if not hits:
            why = next((w for w in warnings if not w.startswith("suspect report")), "no value for this day in the response")
            attempts.append({"endpoint": step.endpoint, "outcome": f"no value: {why}"})
            continue
        unit = hits[0].unit
        if len(hits) == 1:
            value, details = hits[0].value, None
        else:  # ensemble: one mean per model family, combined with equal weight
            value = round(sum(h.value for h in hits) / len(hits), 1)
            details = {h.source.split("/", 1)[-1]: h.value for h in hits}
        if unit != p.unit:
            notes.append(f"Converted from °{unit}.")
            value = _convert(value, unit, p.unit)
            details = {k: _convert(v, unit, p.unit) for k, v in details.items()} if details else None
        attempts.append({"endpoint": step.endpoint, "outcome": "answered"})
        return {
            **p.to_dict(), "value": value, "unit": p.unit, "definition": step.definition, "provider": step.endpoint,
            "reason": step.reason, "as_of": env.as_of, "retrieved_at": env.retrieved_at, "source": env.source,
            **({"per_model": details} if details else {}), "attempts": attempts, "notes": notes,
        }
    return {**p.to_dict(), "value": None, "error": "no provider on the route returned a value", "attempts": attempts, "notes": notes}


def weather_executor(acceptances=None) -> Executor:
    """An executor over the bundled weather sources (independent of what the user registered).

    With `acceptances` (a selection.Acceptances), sources with restricted terms the user has not accepted are left
    out, so the router skips them and says why. Without it every bundled weather source is available.
    """
    from .ping import SOURCES_DIR

    reg = Registry(":memory:")
    for f in sorted(SOURCES_DIR.glob("*.yaml")):
        src = import_source(str(f))
        if acceptances is None or acceptances.accepted(src):
            reg.upsert(src)
    return Executor(reg)


_RESTRICTED_HINT = ("skipped: {sid} has restricted terms ({why}) that you have not accepted; "
                    "review with `nectre-gate sources info {sid}` and accept with `nectre-gate sources enable {sid} --accept-terms`")


def _unavailable(ex: Executor, endpoint: str) -> str | None:
    """Why a step's source can't be used with this executor (restricted terms not accepted), or None."""
    reg = getattr(ex, "registry", None)
    if reg is None:
        return None
    sid = endpoint.split(".", 1)[0]
    try:
        reg.get(sid)
        return None
    except KeyError:
        from .ping import SOURCES_DIR

        for f in SOURCES_DIR.glob("*.yaml"):
            src = import_source(str(f))
            if src.id == sid and src.terms.level == "restricted":
                return _RESTRICTED_HINT.format(sid=sid, why="; ".join(src.terms.restrictions))
        return f"skipped: source {sid} is not available"


def get_weather(metric: str, location: str, day: str | None = None, basis: str = "auto", unit: str = "F", *,
                latitude: float | None = None, longitude: float | None = None, tz: str | None = None,
                executor: Executor | None = None, now: datetime | None = None, plan_only: bool = False,
                acceptances=None) -> dict[str, Any]:
    p = plan(metric, location, day, basis, unit, latitude=latitude, longitude=longitude, tz=tz, now=now)
    if plan_only:
        return p.to_dict()
    return execute(executor or weather_executor(acceptances), p)


__all__ = ["RouteError", "Place", "Step", "Plan", "resolve_place", "plan", "execute", "get_weather", "weather_executor"]
