"""Per-provider adapters: turn each weather source's response into labelled daily highs/lows (`DailyValue`).

Used by `weather/route.py`. Sources measure different things, so each value carries a `definition`:

  climate_report      official NWS climate day (CLI product, IEM daily summary, NCEI GHCN-Daily). Includes peaks
                      between hourly reports, so it is usually >= the hourly maximum.
  hourly_routine_max  highest/lowest *routine* hourly METAR T-group (tenths of degC) for the local day, converted with
                      half-up rounding. This is what Polymarket daily-temperature markets settle on. (The field name says
                      "max"; for lows it holds the minimum.)
  all_obs_max         every report, SPECI included, plus 6-hour max/min remark groups whose window lies inside the day.
                      Should land close to climate_report.
  grid_model          model value for the grid cell (Open-Meteo historical forecast), not the station.
  ensemble_mean       mean of one ensemble family's members (Open-Meteo ensemble).
  point_forecast      forecast for the point/station (NWS gridpoint forecast, GFS MOS).

Days are the station's local civil day (station time zone). The NWS climate day uses local standard time, so during
daylight saving the two can differ by an hour at the edges.
"""

from __future__ import annotations

import math
import re
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from ..executor import CallError, Executor
from .ensemble import members_by_model
from .stations import Station

DEFINITIONS = ("climate_report", "hourly_routine_max", "all_obs_max", "grid_model", "ensemble_mean", "point_forecast")
OBSERVED = ("climate_report", "hourly_routine_max", "all_obs_max")
FORECAST = ("grid_model", "ensemble_mean", "point_forecast")

_sleep: Callable[[float], None] = time.sleep  # replaced in tests


@dataclass(frozen=True)
class DailyValue:
    station: str  # ICAO
    local_date: str  # YYYY-MM-DD in the station's time zone
    metric: str  # high | low
    value: float
    unit: str  # F | C
    source: str  # gateway endpoint, plus "/<model>" where one endpoint returns several models
    definition: str
    as_of: str = ""
    retrieved_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Missing:
    source: str
    reason: str
    local_date: str = ""


# --- conversions and METAR remarks ------------------------------------------------------------------------------------

def round_half_up(x: float) -> int:
    return math.floor(x + 0.5)


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def _tenths(sign: str, digits: str) -> float:
    return (-1 if sign == "1" else 1) * int(digits) / 10


_TGROUP = re.compile(r"(?<!\S)T([01])(\d{3})([01])(\d{3})(?!\S)")
_SIX_HOUR = re.compile(r"(?<!\S)([12])([01])(\d{3})(?!\S)")


def _remarks(raw: str) -> str:
    _, _, rmk = raw.partition(" RMK ")
    return rmk


def tgroup_c(raw: str) -> float | None:
    """Temperature in degC from the T-group remark (e.g. T01061033 -> 10.6), or None."""
    m = _TGROUP.search(_remarks(raw))
    return _tenths(m.group(1), m.group(2)) if m else None


def body_temp_c(raw: str) -> float | None:
    """Whole-degree temperature from the METAR body (e.g. 11/M03 -> 11), used when the T-group is missing."""
    m = re.search(r"(?<!\S)(M?\d{2})/(M?\d{2})?(?!\S)", raw.split(" RMK ")[0])
    if not m:
        return None
    t = m.group(1)
    return -int(t[1:]) if t.startswith("M") else int(t)


def six_hour_extremes_c(raw: str) -> tuple[float | None, float | None]:
    """(6-hour max, 6-hour min) in degC from the 1snTTT / 2snTTT remark groups, if present."""
    hi = lo = None
    for kind, sign, digits in _SIX_HOUR.findall(_remarks(raw)):
        if kind == "1" and hi is None:
            hi = _tenths(sign, digits)
        elif kind == "2" and lo is None:
            lo = _tenths(sign, digits)
    return hi, lo


def _to_unit(c: float, unit: str) -> int:
    return round_half_up(c_to_f(c) if unit == "F" else c)


def _num(x: Any) -> float | None:
    try:
        return float(str(x).strip())
    except (TypeError, ValueError):
        return None


# --- pure parsers: envelope data -> DailyValue ------------------------------------------------------------------------

def parse_iem_cli(data: Any, st: Station, dates: set[str], as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    out = []
    for r in (data or {}).get("results") or []:
        if r.get("valid") not in dates:
            continue
        for metric, key in (("high", "high"), ("low", "low")):
            v = _num(r.get(key))
            if v is not None:
                out.append(DailyValue(st.icao, r["valid"], metric, v, "F", "iem.cli", "climate_report", r.get("product") or as_of, retrieved_at))
    return out


def parse_iem_daily(data: Any, st: Station, as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    out = []
    for r in (data or {}).get("data") or []:
        for metric, key in (("high", "max_tmpf"), ("low", "min_tmpf")):
            v = _num(r.get(key))
            if v is not None and r.get("date"):
                out.append(DailyValue(st.icao, r["date"], metric, v, "F", "iem.daily_summary", "climate_report", as_of, retrieved_at))
    return out


def parse_ghcnd(data: Any, st: Station, dates: set[str], as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    out = []
    for r in data if isinstance(data, list) else []:
        if r.get("DATE") not in dates:
            continue
        for metric, key in (("high", "TMAX"), ("low", "TMIN")):
            v = _num(r.get(key))
            if v is not None:
                out.append(DailyValue(st.icao, r["DATE"], metric, v, "F", "ncei-ghcnd.daily", "climate_report", as_of, retrieved_at))
    return out


@dataclass
class _Obs:
    local: datetime
    raw: str
    routine: bool


_SLP = re.compile(r"(?<!\S)SLP(\d{3}|NO)(?!\S)")


def _routine_minute(obs: list[tuple[int, str]]) -> int | None:
    """Minute past the hour of the routine METARs (e.g. :51).

    Routine hourly reports carry a sea-level-pressure group (SLPnnn / SLPNO); SPECIs normally don't. The most common
    minute among reports with SLP is the routine slot.
    """
    minutes = [minute for minute, raw in obs if _SLP.search(_remarks(raw))]
    return Counter(minutes).most_common(1)[0][0] if minutes else None


def report_temp_c(raw: str) -> tuple[float | None, bool]:
    """(temperature degC, suspect). T-group preferred; suspect when it contradicts the body by more than 1 degC."""
    t, body = tgroup_c(raw), body_temp_c(raw)
    if t is not None and body is not None and abs(t - body) > 1.0:
        return None, True
    return (t if t is not None else body), False


def _obs_values(obs: list[_Obs], st: Station, local_date: str, unit: str, source: str, as_of: str, retrieved_at: str) -> tuple[list[DailyValue], list[Missing]]:
    day_obs = [o for o in obs if o.local.date().isoformat() == local_date]
    routine: list[float] = []
    every: list[float] = []
    suspects: list[Missing] = []
    for o in day_obs:
        c, suspect = report_temp_c(o.raw)
        if suspect:
            suspects.append(Missing(source, f"suspect report excluded (T-group contradicts body temperature): {o.raw}", local_date))
            continue
        if c is not None:
            every.append(c)
            if o.routine:
                routine.append(c)
        if (o.local - timedelta(hours=6)).date() == o.local.date():  # 6-hour window entirely inside this local day
            hi, lo = six_hour_extremes_c(o.raw)
            every += [x for x in (hi, lo) if x is not None]
    out = []
    if routine:
        out.append(DailyValue(st.icao, local_date, "high", _to_unit(max(routine), unit), unit, source, "hourly_routine_max", as_of, retrieved_at))
        out.append(DailyValue(st.icao, local_date, "low", _to_unit(min(routine), unit), unit, source, "hourly_routine_max", as_of, retrieved_at))
    if every:
        out.append(DailyValue(st.icao, local_date, "high", _to_unit(max(every), unit), unit, source, "all_obs_max", as_of, retrieved_at))
        out.append(DailyValue(st.icao, local_date, "low", _to_unit(min(every), unit), unit, source, "all_obs_max", as_of, retrieved_at))
    return out, suspects


def day_covered(obs_local: list[datetime], local_date: str, tz: str) -> bool:
    """True if observations span the whole local day (first within 1 h of midnight, last within 1 h of the next)."""
    start = datetime.combine(date.fromisoformat(local_date), datetime.min.time(), ZoneInfo(tz))
    end = start + timedelta(days=1)
    inside = [t for t in obs_local if start <= t < end]
    return bool(inside) and min(inside) - start <= timedelta(hours=1) and end - max(inside) <= timedelta(hours=1)


def parse_iem_obhistory(data: Any, st: Station, local_date: str, unit: str = "F", as_of: str = "", retrieved_at: str = "",
                        full_day: bool = True) -> tuple[list[DailyValue], list[Missing]]:
    """Daily values from IEM observation history. With full_day=False a day in progress returns its values so far."""
    tz = ZoneInfo(st.tz)
    # IEM mixes in MADIS high-frequency 5-minute records (suffix MADISHF). They are not METARs, carry only whole-degree
    # temperatures (with a synthetic T-group), and never count for settlement, so they are dropped.
    rows = [r for r in (data or {}).get("data") or [] if r.get("raw") and r.get("utc_valid") and "MADISHF" not in r["raw"]]
    obs_t = [datetime.strptime(r["utc_valid"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).astimezone(tz) for r in rows]
    minute = _routine_minute([(t.minute, r["raw"]) for t, r in zip(obs_t, rows)])
    obs = [_Obs(t, r["raw"], t.minute == minute) for t, r in zip(obs_t, rows)]
    if full_day and not day_covered(obs_t, local_date, st.tz):
        return [], [Missing("iem.obhistory", "observations do not cover the whole local day", local_date)]
    return _obs_values(obs, st, local_date, unit, "iem.obhistory", as_of, retrieved_at)


def parse_metar(data: Any, st: Station, dates: set[str], unit: str = "F", as_of: str = "", retrieved_at: str = "",
                full_day: bool = True) -> tuple[list[DailyValue], list[Missing]]:
    tz = ZoneInfo(st.tz)
    rows = [r for r in data if isinstance(r, dict) and r.get("rawOb") and r.get("obsTime")] if isinstance(data, list) else []
    obs = [_Obs(datetime.fromtimestamp(int(r["obsTime"]), timezone.utc).astimezone(tz), r["rawOb"], r.get("metarType", "METAR") == "METAR") for r in rows]
    values, missing = [], []
    for d in sorted(dates):
        if not full_day or day_covered([o.local for o in obs], d, st.tz):
            v, m = _obs_values(obs, st, d, unit, "aviationweather.metar", as_of, retrieved_at)
            values += v
            missing += m
        else:
            missing.append(Missing("aviationweather.metar", "requested METAR window does not cover the whole local day", d))
    return values, missing


def parse_om_daily(data: Any, st: Station, dates: set[str], source: str, as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    daily = (data or {}).get("daily") or {}
    unit = "C" if "C" in str(((data or {}).get("daily_units") or {}).get("temperature_2m_max", "°F")) else "F"
    out = []
    for i, d in enumerate(daily.get("time") or []):
        if d not in dates:
            continue
        for metric, key in (("high", "temperature_2m_max"), ("low", "temperature_2m_min")):
            series = daily.get(key) or []
            if i < len(series) and series[i] is not None:
                out.append(DailyValue(st.icao, d, metric, round(float(series[i]), 1), unit, source, "grid_model", as_of, retrieved_at))
    return out


def parse_om_ensemble(data: Any, st: Station, dates: set[str], as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    daily = (data or {}).get("daily") or {}
    units = str((data or {}).get("daily_units") or {})
    unit = "C" if "°C" in units else "F"
    out = []
    for d in sorted(set(daily.get("time") or []) & dates):
        for metric, var in (("high", "temperature_2m_max"), ("low", "temperature_2m_min")):
            for family, members in sorted(members_by_model(data, var, d).items()):
                if len(members) >= 10:  # a family with fewer than 10 members is not a usable ensemble
                    out.append(DailyValue(st.icao, d, metric, round(statistics.fmean(members), 1), unit,
                                          f"open-meteo-ensemble/{family}", "ensemble_mean", as_of, retrieved_at))
    return out


def parse_nws_forecast(data: Any, st: Station, dates: set[str], as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    """Daytime period -> that day's high; the night starting on day D -> the low of day D+1 (lows land at dawn)."""
    out = []
    for p in ((data or {}).get("properties") or {}).get("periods") or []:
        start = datetime.fromisoformat(p["startTime"]).astimezone(ZoneInfo(st.tz))
        if p.get("isDaytime"):
            d, metric = start.date(), "high"
        else:
            d, metric = (start + timedelta(hours=12)).date(), "low"
        v = _num(p.get("temperature"))
        if d.isoformat() in dates and v is not None:
            out.append(DailyValue(st.icao, d.isoformat(), metric, v, p.get("temperatureUnit", "F"), "nws.forecast", "point_forecast", as_of, retrieved_at))
    return out


def parse_mos(data: Any, st: Station, dates: set[str], as_of: str = "", retrieved_at: str = "") -> list[DailyValue]:
    """GFS MOS n_x alternates: the value valid at 00Z is the daytime max, at 12Z the overnight min (US stations)."""
    out = []
    for r in (data or {}).get("data") or []:
        v = _num(r.get("n_x"))
        if v is None or not r.get("ftime"):
            continue
        ft = datetime.strptime(r["ftime"][:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        if ft.hour == 0:
            metric = "high"
        elif ft.hour == 12:
            metric = "low"
        else:
            continue
        d = ft.astimezone(ZoneInfo(st.tz)).date().isoformat()
        if d in dates:
            out.append(DailyValue(st.icao, d, metric, v, "F", f"iem.mos/{r.get('model', 'GFS')}", "point_forecast", str(r.get("runtime") or as_of), retrieved_at))
    return out


# --- fetching ----------------------------------------------------------------------------------------------------------

def _call(ex: Executor, key: str, params: dict[str, Any], tries: int = 2, backoff: float = 2.0):
    """Executor call with a small retry for timeouts and upstream 5xx. Returns (envelope, error)."""
    err = ""
    for attempt in range(tries):
        try:
            env = ex.call(key, params)
            if env.status < 500:
                return (env, "") if env.status == 200 else (None, f"HTTP {env.status}")
            err = f"HTTP {env.status}"
        except CallError as e:
            err = str(e)
            if "failed" not in err:  # bad params / blocked host: retrying will not help
                break
        if attempt + 1 < tries:
            _sleep(backoff * (attempt + 1))
    return None, err[:120]


def last_mos_runtime(now: datetime) -> str:
    """Most recent 00Z/12Z GFS MOS cycle that is at least 6 h old (IEM needs time to ingest it)."""
    t = now.astimezone(timezone.utc) - timedelta(hours=6)
    return t.replace(hour=(t.hour // 12) * 12, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")
