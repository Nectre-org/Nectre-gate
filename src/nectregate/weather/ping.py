"""Smoke-test every weather source for one station and report status, latency and freshness."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..executor import CallError, Executor
from ..importers import import_source
from ..registry import Registry
from .stations import Station

SOURCES_DIR = Path(__file__).resolve().parent.parent / "weather_sources"


def _checks(st: Station) -> list[tuple[str, dict[str, Any]]]:
    now = datetime.now(timezone.utc)
    yday = (now - timedelta(days=1)).date().isoformat()
    runtime = now.replace(hour=(now.hour // 12) * 12, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")
    base = {"latitude": st.lat, "longitude": st.lon}
    return [
        ("open-meteo-ensemble.forecast", {**base, "timezone": st.tz, "forecast_days": 2, "models": "gfs025"}),
        ("open-meteo-historical-forecast.forecast", {**base, "start_date": yday, "end_date": yday, "timezone": st.tz}),
        ("nws.points", base),
        ("nws.latest_observation", {"station": st.icao}),
        ("iem.cli", {"station": st.icao, "year": now.year}),
        ("iem.obhistory", {"station": st.iem_id, "network": st.iem_network, "date": yday}),
        ("iem.daily_summary", {"station": st.iem_id, "network": st.iem_network, "date": yday}),
        ("iem.mos", {"station": st.icao, "runtime": runtime, "model": "GFS"}),
        ("iem.asos_csv", {"station": st.iem_id, "sts": f"{yday}T00:00Z", "ets": f"{yday}T06:00Z"}),
        ("aviationweather.metar", {"ids": st.icao, "hours": 2}),
        ("ncei-ghcnd.daily", {"stations": st.ghcn, "startDate": (now - timedelta(days=30)).date().isoformat(), "endDate": (now - timedelta(days=20)).date().isoformat()}),
    ]


def ping(st: Station) -> list[dict[str, Any]]:
    reg = Registry(":memory:")
    for f in sorted(SOURCES_DIR.glob("*.yaml")):
        reg.upsert(import_source(str(f)))
    ex = Executor(reg)
    rows = []
    for key, params in _checks(st):
        t0 = time.monotonic()
        try:
            env = ex.call(key, params)
            ok = env.status == 200 and bool(env.data)
            note = "" if ok else f"HTTP {env.status}" if env.status != 200 else "empty response"
            rows.append({"endpoint": key, "ok": ok, "ms": int((time.monotonic() - t0) * 1000), "as_of": env.as_of, "note": note})
        except CallError as e:
            rows.append({"endpoint": key, "ok": False, "ms": int((time.monotonic() - t0) * 1000), "as_of": "", "note": str(e)[:80]})
    return rows


def grib_deps() -> dict[str, bool]:
    out = {}
    for label, mod in [("herbie (HRRR/GFS/GEFS/NBM)", "herbie"), ("ecmwf-opendata (IFS/AIFS)", "ecmwf.opendata"), ("cfgrib", "cfgrib"), ("xarray", "xarray")]:
        try:
            __import__(mod)
            out[label] = True
        except ImportError:
            out[label] = False
    return out
