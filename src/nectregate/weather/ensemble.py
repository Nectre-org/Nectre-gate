"""Turn Open-Meteo ensemble members into bracket probabilities (uncalibrated)."""

from __future__ import annotations

import re
import statistics
from collections import Counter
from typing import Any

import httpx

from .stations import Station

URL = "https://ensemble-api.open-meteo.com/v1/ensemble"


def fetch(station: Station, models: str = "gfs025,ecmwf_ifs025,icon_seamless", days: int = 4, daily: str = "temperature_2m_max,temperature_2m_min") -> dict[str, Any]:
    resp = httpx.get(
        URL,
        params={
            "latitude": station.lat, "longitude": station.lon, "models": models, "daily": daily,
            "forecast_days": days, "temperature_unit": "fahrenheit", "timezone": station.tz,
        },
        headers={"User-Agent": "nectre-gate/0.1"},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def members_by_model(payload: dict[str, Any], var: str, day: str) -> dict[str, list[float]]:
    """{model: [member values]} for one variable and ISO date. Control run counts as a member."""
    daily = payload["daily"]
    idx = daily["time"].index(day)
    out: dict[str, list[float]] = {}
    for key, series in daily.items():
        m = re.fullmatch(rf"{re.escape(var)}(?:_member\d+)?(?:_(?P<model>.+))?", key)
        if not m:
            continue
        value = series[idx]
        if value is not None:
            out.setdefault(m.group("model") or "ensemble", []).append(value)
    return out


def summarize(values: list[float], thresholds: list[float]) -> dict[str, Any]:
    """Whole-degree histogram (settlement rounds to whole degrees) and P(value >= t)."""
    rounded = [round(v) for v in values]
    n = len(rounded)
    return {
        "members": n,
        "mean": round(statistics.fmean(values), 1),
        "stdev": round(statistics.pstdev(values), 1),
        "min": min(rounded),
        "max": max(rounded),
        "histogram": dict(sorted(Counter(rounded).items())),
        "p_at_or_above": {f"{t:g}": round(sum(r >= t for r in rounded) / n, 3) for t in thresholds},
    }


def bracket_odds(payload: dict[str, Any], var: str, day: str, thresholds: list[float]) -> dict[str, Any]:
    """Per-model summaries plus an equal-weight blend of models (each model counts once)."""
    by_model = members_by_model(payload, var, day)
    if not by_model:
        raise ValueError(f"no members for {var} on {day}; dates available: {payload['daily']['time']}")
    result = {m: summarize(v, thresholds) for m, v in sorted(by_model.items())}
    blend = {
        f"{t:g}": round(statistics.fmean(s["p_at_or_above"][f"{t:g}"] for s in result.values()), 3) for t in thresholds
    }
    return {"day": day, "variable": var, "models": result, "blend_p_at_or_above": blend}
