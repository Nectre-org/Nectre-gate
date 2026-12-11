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
        # Settlement stations named in Polymarket daily-temperature market rules (Dec 2026). Note NYC settles on LaGuardia
        # and Chicago on O'Hare, not on the Central Park / Midway entries above.
        Station("lga", "New York (LaGuardia)", "KLGA", "LGA", "NY_ASOS", "USW00014732", 40.7795, -73.8803, "America/New_York", "OKX"),
        Station("ord", "Chicago (O'Hare)", "KORD", "ORD", "IL_ASOS", "USW00094846", 41.9602, -87.9316, "America/Chicago", "LOT"),
        Station("atl", "Atlanta (Hartsfield-Jackson)", "KATL", "ATL", "GA_ASOS", "USW00013874", 33.6297, -84.4422, "America/New_York", "FFC"),
        Station("dal", "Dallas (Love Field)", "KDAL", "DAL", "TX_ASOS", "USW00013960", 32.8384, -96.8358, "America/Chicago", "FWD"),
        Station("hou", "Houston (Hobby)", "KHOU", "HOU", "TX_ASOS", "USW00012918", 29.6458, -95.2821, "America/Chicago", "HGX"),
        Station("sea", "Seattle (Sea-Tac)", "KSEA", "SEA", "WA_ASOS", "USW00024233", 47.4447, -122.3144, "America/Los_Angeles", "SEW"),
        Station("sfo", "San Francisco (International)", "KSFO", "SFO", "CA_ASOS", "USW00023234", 37.6196, -122.3656, "America/Los_Angeles", "MTR"),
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
