"""Command line: manage sources, try searches and calls, run the server or the routing eval."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from .executor import CallError, Executor
from .importers import import_source
from .registry import Registry
from .router import Router

DEMO_DIR = Path(__file__).resolve().parent / "demo_sources"
WEATHER_DIR = Path(__file__).resolve().parent / "weather_sources"


def _parse_kv(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"expected key=value, got {pair!r}")
        k, v = pair.split("=", 1)
        out[k] = v
    return out


def run_eval(registry: Registry, path: str, router: Router | None = None) -> dict[str, Any]:
    router = router or Router(registry)
    cases = yaml.safe_load(Path(path).read_text())
    top1 = top3 = 0
    misses = []
    for case in cases:
        keys = [m.key for m in router.search(case["question"], 3)]
        if keys[:1] == [case["expect"]]:
            top1 += 1
        if case["expect"] in keys:
            top3 += 1
        else:
            misses.append({"question": case["question"], "expect": case["expect"], "got": keys})
    n = len(cases)
    return {"mode": router.mode, "cases": n, "top1": top1 / n, "top3": top3 / n, "misses": misses}


def _weather(args: argparse.Namespace) -> None:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from .weather import ensemble, grib, ping
    from .weather.stations import STATIONS, get_station

    if args.wcmd == "stations":
        for s in STATIONS.values():
            print(f"{s.key:5} {s.icao}  {s.ghcn}  {s.iem_network:8} {s.name}")
        return
    st = get_station(args.station)
    if args.wcmd == "ping":
        rows = ping.ping(st)
        print(f"Station {st.icao} ({st.name})")
        for r in rows:
            print(f"  {'OK  ' if r['ok'] else 'FAIL'} {r['endpoint']:44} {r['ms']:5} ms  {r['as_of'][:25]:25} {r['note']}")
        print("GRIB tooling (pip install -e '.[weather]'):")
        for label, ok in ping.grib_deps().items():
            print(f"  {'OK  ' if ok else 'MISSING'} {label}")
        if any(not r["ok"] for r in rows):
            sys.exit(1)
    elif args.wcmd == "ensemble":
        day = args.day or (datetime.now(ZoneInfo(st.tz)) + timedelta(days=1)).date().isoformat()
        thresholds = [float(t) for t in args.thresholds.split(",") if t]
        payload = ensemble.fetch(st, models=args.models)
        out = ensemble.bracket_odds(payload, args.var, day, thresholds)
        print(json.dumps({"station": st.icao, **out, "note": "raw, uncalibrated ensemble odds; compare against iem.cli history before trusting"}, indent=2))
    elif args.wcmd == "grib":
        print(json.dumps(grib.herbie_point(st, args.model, args.fxx, args.search, args.product), indent=2))
    elif args.wcmd == "ecmwf":
        print(json.dumps(grib.ecmwf_point(st, args.model, args.step), indent=2))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="nectre-gate", description=__doc__)
    ap.add_argument("--db", help="registry database path (default ~/.nectre-gate/registry.db or $NECTREGATE_DB)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="register a source from an OpenAPI spec or YAML manifest (path or URL)")
    a.add_argument("location")
    a.add_argument("--id")
    a.add_argument("--name")
    a.add_argument("--base-url")
    sub.add_parser("load-demo", help="register the bundled demo sources")
    sub.add_parser("load-weather", help="register the bundled weather/forecast sources (Open-Meteo, NWS, IEM, ...)")
    w = sub.add_parser("weather", help="pull temperature-market data: ping, ensemble, grib, ecmwf, stations")
    wsub = w.add_subparsers(dest="wcmd", required=True)
    wsub.add_parser("stations", help="list known settlement stations")
    wp = wsub.add_parser("ping", help="smoke-test every weather source for a station")
    wp.add_argument("--station", default="nyc")
    we = wsub.add_parser("ensemble", help="bracket probabilities from Open-Meteo ensemble members")
    we.add_argument("--station", default="nyc")
    we.add_argument("--day", help="local date YYYY-MM-DD (default: tomorrow in the station's time zone)")
    we.add_argument("--var", default="temperature_2m_max", choices=["temperature_2m_max", "temperature_2m_min"])
    we.add_argument("--thresholds", default="", help="comma-separated whole degrees F, e.g. 45,47,49")
    we.add_argument("--models", default="gfs025,ecmwf_ifs025,icon_seamless")
    wg = wsub.add_parser("grib", help="nearest-gridpoint value from HRRR/GFS/GEFS/NBM via Herbie")
    wg.add_argument("--station", default="nyc")
    wg.add_argument("--model", default="hrrr", choices=["hrrr", "gfs", "gefs", "nbm"])
    wg.add_argument("--fxx", type=int, default=6, help="forecast hour")
    wg.add_argument("--search", help="GRIB regex, e.g. ':TMP:2 m above ground'")
    wg.add_argument("--product")
    wc = wsub.add_parser("ecmwf", help="latest ECMWF open-data (IFS or AIFS) value at a station")
    wc.add_argument("--station", default="nyc")
    wc.add_argument("--model", default="ifs", choices=["ifs", "aifs-single"])
    wc.add_argument("--step", type=int, default=24)
    sub.add_parser("list", help="list registered sources")
    s = sub.add_parser("show", help="print a source as YAML")
    s.add_argument("id")
    r = sub.add_parser("remove", help="remove a source")
    r.add_argument("id")
    q = sub.add_parser("search", help="rank endpoints for a question")
    q.add_argument("question")
    q.add_argument("-n", type=int, default=5)
    c = sub.add_parser("call", help="call an endpoint: nectre-gate call source.endpoint key=value ...")
    c.add_argument("endpoint")
    c.add_argument("params", nargs="*")
    e = sub.add_parser("eval", help="score routing accuracy on a YAML file of {question, expect}")
    e.add_argument("file")
    v = sub.add_parser("serve", help="run the MCP server")
    v.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8765)

    args = ap.parse_args(argv)
    reg = Registry(args.db)

    if args.cmd == "add":
        src = import_source(args.location, id=args.id, name=args.name, base_url=args.base_url)
        reg.upsert(src)
        print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
        if src.auth.type != "none":
            print(f"  needs a secret in env var {src.auth.env}")
    elif args.cmd == "load-demo":
        for f in sorted(DEMO_DIR.glob("*.yaml")):
            src = import_source(str(f))
            reg.upsert(src)
            print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
    elif args.cmd == "load-weather":
        for f in sorted(WEATHER_DIR.glob("*.yaml")):
            src = import_source(str(f))
            reg.upsert(src)
            print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
    elif args.cmd == "weather":
        _weather(args)
    elif args.cmd == "list":
        for src in reg.all():
            print(f"{src.id:24} {len(src.endpoints):3} endpoints  {src.name}")
    elif args.cmd == "show":
        print(yaml.safe_dump(reg.get(args.id).model_dump(by_alias=True, exclude_none=True), sort_keys=False))
    elif args.cmd == "remove":
        print("removed" if reg.remove(args.id) else "not found")
    elif args.cmd == "search":
        router = Router(reg)
        for m in router.search(args.question, args.n):
            d = m.to_dict()
            print(f"{d['score']:8.3f}  {d['endpoint']:40} {d['summary']}")
    elif args.cmd == "call":
        try:
            env = Executor(reg).call(args.endpoint, _parse_kv(args.params))
        except CallError as err:
            sys.exit(f"error: {err}")
        print(json.dumps(env.model_dump(), indent=2, ensure_ascii=False))
    elif args.cmd == "eval":
        print(json.dumps(run_eval(reg, args.file), indent=2))
    elif args.cmd == "serve":
        from .server import build_server

        server = build_server(reg)
        if args.http:
            server.run("streamable-http", host=args.host, port=args.port)
        else:
            server.run()


if __name__ == "__main__":
    main()
