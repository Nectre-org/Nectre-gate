"""Settlement stations for daily-temperature markets, with the ids each data source wants.

Always confirm the station in a market's own rules before trading; these are the usual ones.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Station:
    key: str  # short name used on the command line
    name: str
    icao: str  # METAR / NWS / MOS / CLI id
    iem_id: str  # IEM station id (ICAO without the K)
    iem_network: str
    ghcn: str  # GHCN-Daily id
    lat: float
    lon: float
    tz: str
    wfo: str  # NWS forecast office


STATIONS: dict[str, Station] = {
    s.key: s
    for s in [
        Station("nyc", "New York (Central Park)", "KNYC", "NYC", "NY_ASOS", "USW00094728", 40.7789, -73.9692, "America/New_York", "OKX"),
        Station("chi", "Chicago (Midway)", "KMDW", "MDW", "IL_ASOS", "USW00014819", 41.7868, -87.7522, "America/Chicago", "LOT"),
        Station("mia", "Miami (International)", "KMIA", "MIA", "FL_ASOS", "USW00012839", 25.7959, -80.2870, "America/New_York", "MFL"),
        Station("aus", "Austin (Bergstrom)", "KAUS", "AUS", "TX_ASOS", "USW00013904", 30.1945, -97.6699, "America/Chicago", "EWX"),
        Station("den", "Denver (International)", "KDEN", "DEN", "CO_ASOS", "USW00003017", 39.8561, -104.6737, "America/Denver", "BOU"),
        Station("phl", "Philadelphia (International)", "KPHL", "PHL", "PA_ASOS", "USW00013739", 39.8721, -75.2407, "America/New_York", "PHI"),
        Station("lax", "Los Angeles (LAX)", "KLAX", "LAX", "CA_ASOS", "USW00023174", 33.9425, -118.4081, "America/Los_Angeles", "LOX"),
    ]
}


def get_station(key: str) -> Station:
    k = key.lower()
    if k in STATIONS:
        return STATIONS[k]
    for s in STATIONS.values():
        if k in (s.icao.lower(), s.iem_id.lower()):
            return s
    raise SystemExit(f"unknown station {key!r}; known: {', '.join(STATIONS)}")
