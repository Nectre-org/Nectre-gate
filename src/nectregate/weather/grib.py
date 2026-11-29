"""Point forecasts from GRIB model files: HRRR / GFS / GEFS / NBM via Herbie, IFS / AIFS via ecmwf-opendata.

Needs the optional extra:  pip install -e ".[weather]"
Only the fields you ask for are downloaded (Herbie reads the .idx file and fetches byte ranges).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .stations import Station

CYCLE_HOURS = {"hrrr": 1, "nbm": 1, "gfs": 6, "gefs": 6, "rap": 1}
DEFAULT_SEARCH = {
    "hrrr": ":TMP:2 m above ground",
    "gfs": ":TMP:2 m above ground",
    "gefs": ":TMP:2 m above ground",
    "nbm": ":TMP:2 m above ground",
}
DEFAULT_PRODUCT = {"hrrr": "sfc", "gfs": "pgrb2.0p25", "gefs": "atmos.25", "nbm": "co"}


def _require(*mods: str) -> None:
    for m in mods:
        try:
            __import__(m)
        except ImportError:
            raise SystemExit('missing optional dependencies; run: pip install -e ".[weather]"') from None


def _nearest(ds: Any, lat: float, lon: float) -> Any:
    """Nearest grid point for regular (1-D) and projected (2-D lat/lon) grids."""
    lats = np.asarray(ds["latitude"].values)
    lons = np.asarray(ds["longitude"].values)
    lon360 = lon % 360 if lons.max() > 180 else lon
    if lats.ndim == 1:
        iy = int(np.abs(lats - lat).argmin())
        ix = int(np.abs(lons - lon360).argmin())
        return ds.isel(latitude=iy, longitude=ix)
    dist = (lats - lat) ** 2 + ((lons - lon360 + 180) % 360 - 180) ** 2 * np.cos(np.radians(lat)) ** 2
    iy, ix = np.unravel_index(dist.argmin(), dist.shape)
    return ds.isel(y=iy, x=ix)


def _scalars(point: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, var in point.data_vars.items():
        vals = np.atleast_1d(var.values)
        units = var.attrs.get("units", "")
        v = [float(x) for x in vals.ravel()]
        if units == "K":
            v = [round((x - 273.15) * 9 / 5 + 32, 1) for x in v]
            units = "degF"
        out[name] = {"values": v if len(v) > 1 else v[0], "units": units, "long_name": var.attrs.get("long_name", "")}
    return out


def herbie_point(
    station: Station, model: str = "hrrr", fxx: int = 6, search: str | None = None, product: str | None = None,
    run: datetime | None = None, lookback_cycles: int = 6,
) -> dict[str, Any]:
    """Nearest-gridpoint values at a station for the newest run that is actually on the server."""
    _require("herbie", "cfgrib", "xarray")
    from herbie import Herbie

    model = model.lower()
    step = CYCLE_HOURS.get(model, 6)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    start = run or now - timedelta(hours=now.hour % step)
    tried = []
    for i in range(lookback_cycles):
        cycle = start - timedelta(hours=step * i)
        tried.append(cycle.isoformat())
        h = Herbie(cycle, model=model, product=product or DEFAULT_PRODUCT.get(model, "sfc"), fxx=fxx, verbose=False)
        if h.grib is None:
            continue
        ds = h.xarray(search or DEFAULT_SEARCH.get(model, ":TMP:2 m above ground"), remove_grib=True)
        ds = ds[0] if isinstance(ds, list) else ds
        return {
            "model": model, "run": cycle.isoformat() + "Z", "forecast_hour": fxx,
            "valid": str(ds["valid_time"].values)[:19] + "Z", "station": station.icao,
            "grid_point": {k: float(np.asarray(_nearest(ds, station.lat, station.lon)[k].values)) for k in ("latitude", "longitude")},
            "values": _scalars(_nearest(ds, station.lat, station.lon)),
            "source": h.grib,
        }
    raise RuntimeError(f"no {model} run found; tried {tried}")


def nbm_inventory(model_run: datetime, fxx: int = 24, product: str = "co") -> str:
    """List the fields in an NBM file (percentile/probability variables vary by cycle and product)."""
    _require("herbie")
    from herbie import Herbie

    return str(Herbie(model_run, model="nbm", product=product, fxx=fxx, verbose=False).inventory())


def ecmwf_point(
    station: Station, model: str = "ifs", step: int = 24, param: str = "2t", cache_dir: str | Path | None = None
) -> dict[str, Any]:
    """Latest ECMWF open-data field (model 'ifs' or 'aifs-single') at a station's nearest grid point."""
    _require("ecmwf.opendata", "cfgrib", "xarray")
    import xarray as xr
    from ecmwf.opendata import Client

    cache = Path(cache_dir or Path.home() / ".nectre-gate" / "cache" / "ecmwf")
    cache.mkdir(parents=True, exist_ok=True)
    client = Client(source="ecmwf", model=model, resol="0p25")
    target = cache / f"{model}_{param}_step{step}.grib2"
    result = client.retrieve(type="fc", stream="oper", step=step, param=param, target=str(target))
    ds = xr.open_dataset(target, engine="cfgrib", backend_kwargs={"indexpath": ""})
    point = _nearest(ds, station.lat, station.lon)
    return {
        "model": model, "run": str(result.datetime), "forecast_hour": step,
        "valid": str(ds["valid_time"].values)[:19] + "Z", "station": station.icao,
        "values": _scalars(point), "file": str(target),
    }
