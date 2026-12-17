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
from .selection import DisabledFinder, Selection, enable_open_on_first_run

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
    cases = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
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
    if args.wcmd == "get":
        st = None
    else:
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
    elif args.wcmd == "get":
        from .weather import route

        try:
            from .selection import Acceptances

            out = route.get_weather(args.metric, args.location, args.date, args.basis, args.unit, latitude=args.lat,
                                    longitude=args.lon, tz=args.tz, plan_only=args.plan,
                                    acceptances=Acceptances.for_registry(Registry(args.db)))
        except route.RouteError as err:
            sys.exit(f"error: {err}")
        print(json.dumps(out, indent=2, ensure_ascii=False))
        if not args.plan and out.get("value") is None:
            sys.exit(1)


def _terms_notice(sources) -> None:
    restricted = [s for s in sources if s.terms.level == "restricted"]
    if restricted:
        print("\nNote: these sources have RESTRICTED terms. Read them before relying on the data:")
        for s in restricted:
            print(f"  {s.id}: {'; '.join(s.terms.restrictions)}")
        print("Review any source with `nectre-gate sources info <id>`, or remove it with `nectre-gate sources disable <id>`.")


def _enable(sel: Selection, entries, accept_terms: bool) -> None:
    skipped = []
    for e in entries:
        if e.custom:
            continue
        if e.level == "restricted" and not sel.acceptances.accepted(e.source):
            if not accept_terms:
                skipped.append(e)
                continue
            print(f"accepting terms of {e.id}: {'; '.join(e.source.terms.restrictions)}")
        sel.select(e.id, accept_terms=accept_terms)
    on, _ = sel.apply()
    for e in on:
        print(f"enabled {e.id} ({len(e.source.endpoints)} endpoints, {e.level})")
    already = [e for e in entries if e.enabled and e not in on and e not in skipped]
    if already:
        print(f"{len(already)} already enabled")
    if skipped:
        print(f"\nSkipped {len(skipped)} sources with RESTRICTED terms (not enabled):")
        for e in skipped:
            print(f"  {e.id:32} {'; '.join(e.source.terms.restrictions)}")
        print("Read them with `nectre-gate sources info <id>`; enable with `--accept-terms` or in `nectre-gate select`.")


def _sources(args: argparse.Namespace, reg: Registry) -> None:
    from .selection import LEVEL_LABEL, describe_terms

    sel = Selection(reg)
    if args.scmd == "list":
        rows = sel.filter(category=args.category, level=args.level, enabled=True if args.enabled else None)
        cat = None
        for e in rows:
            if e.category != cat:
                cat = e.category
                print(f"{cat}")
            print(f"  {'[x]' if e.enabled else '[ ]'} {LEVEL_LABEL[e.level]:10} {e.id:32} {len(e.source.endpoints):3} ep  "
                  f"{e.source.name}")
        on = [e for e in sel.entries if e.enabled]
        print(f"\n{len(on)} of {len(sel.entries)} sources enabled; "
              f"{sum(e.level == 'restricted' for e in on)} of them restricted.")
        return
    if args.scmd == "info":
        try:
            e = sel.get(args.id)
        except KeyError as err:
            sys.exit(f"error: {str(err).strip(chr(39) + chr(34))}")
        s = e.source
        print(f"{s.name} ({s.id})  [{e.category}]  {'ENABLED' if e.enabled else 'not enabled'}")
        print(s.description)
        print(f"Homepage: {s.homepage}")
        for ln in describe_terms(s):
            print(ln)
        if s.terms.level == "restricted":
            print("Accepted: " + ("yes" if sel.acceptances.accepted(s) else "no"))
        print("Endpoints:")
        for ep in s.endpoints:
            print(f"  {s.id}.{ep.id:28} {ep.summary}")
        return
    if args.ids:
        try:
            entries = [sel.get(i) for i in args.ids]
        except KeyError as err:
            sys.exit(f"error: {str(err).strip(chr(39) + chr(34))}")
    elif args.category or args.level or getattr(args, "all", False):
        entries = sel.filter(category=args.category, level=args.level)
    else:
        sys.exit("name source ids, or use --category / --level" + (" / --all" if args.scmd == "disable" else ""))
    if args.scmd == "enable":
        _enable(sel, entries, args.accept_terms)
    else:
        for e in entries:
            sel.deselect(e.id)
        _, off = sel.apply()
        for e in off:
            print(f"disabled {e.id}")
        if not off:
            print("nothing to disable")


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows defaults to a legacy code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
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
    lc = sub.add_parser("load-catalog", help="register the bundled connector catalog (restricted sources need --accept-terms)")
    lc.add_argument("--category", help="only this category; see `nectre-gate catalog`")
    lc.add_argument("--accept-terms", action="store_true", help="also enable sources with restricted terms, accepting them")
    sub.add_parser("select", help="interactive terminal client: choose which data sources to enable, with their terms shown")
    so = sub.add_parser("sources", help="list, inspect, enable or disable bundled sources (scriptable version of `select`)")
    sosub = so.add_subparsers(dest="scmd", required=True)
    sl = sosub.add_parser("list", help="sources with their terms level and whether they are enabled")
    sl.add_argument("--category")
    sl.add_argument("--level", choices=["open", "conditions", "restricted"])
    sl.add_argument("--enabled", action="store_true", help="only enabled sources")
    si = sosub.add_parser("info", help="full terms and endpoints for one source")
    si.add_argument("id")
    se = sosub.add_parser("enable", help="enable sources by id, category or terms level")
    se.add_argument("ids", nargs="*")
    se.add_argument("--category")
    se.add_argument("--level", choices=["open", "conditions", "restricted"])
    se.add_argument("--accept-terms", action="store_true", help="accept the terms of restricted sources being enabled")
    sd = sosub.add_parser("disable", help="disable sources by id, category or terms level")
    sd.add_argument("ids", nargs="*")
    sd.add_argument("--category")
    sd.add_argument("--level", choices=["open", "conditions", "restricted"])
    sd.add_argument("--all", action="store_true", help="disable every bundled source")
    sub.add_parser("catalog", help="list bundled connector categories, sources and endpoint counts")
    ck = sub.add_parser("check", help="call every bundled endpoint with its sample params and report what returns data")
    ck.add_argument("sources", nargs="*", help="source ids to check (default: all bundled)")
    ck.add_argument("--category", help="only this catalog category")
    ck.add_argument("--json", action="store_true")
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
    wgt = wsub.add_parser("get", help="daily high/low routed to the right provider by fixed rules, with fallbacks")
    wgt.add_argument("--location", required=True, help="station key/ICAO (lga, KORD), any ICAO, or 'lat,lon'")
    wgt.add_argument("--metric", default="high", choices=["high", "low"])
    wgt.add_argument("--date", help="YYYY-MM-DD local to the place (default today)")
    wgt.add_argument("--basis", default="auto", choices=["auto", "official", "settlement", "forecast"])
    wgt.add_argument("--unit", default="F", choices=["F", "C"])
    wgt.add_argument("--lat", type=float)
    wgt.add_argument("--lon", type=float)
    wgt.add_argument("--tz", help="IANA time zone for places outside the station list, e.g. Europe/London")
    wgt.add_argument("--plan", action="store_true", help="print the route only; make no calls")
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
    if args.cmd in ("serve", "search", "call"):
        n = enable_open_on_first_run(reg)
        if n:  # stderr: stdout belongs to the MCP protocol
            print(f"nectre-gate: first run, enabled {n} OPEN sources (no usage restrictions). "
                  "Add more with `nectre-gate select`.", file=sys.stderr)

    if args.cmd == "add":
        src = import_source(args.location, id=args.id, name=args.name, base_url=args.base_url)
        reg.upsert(src)
        print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
        if src.auth.type != "none":
            print(f"  needs a secret in env var {src.auth.env}")
    elif args.cmd == "load-demo":
        loaded = [import_source(str(f)) for f in sorted(DEMO_DIR.glob("*.yaml"))]
        for src in loaded:
            reg.upsert(src)
            print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
        _terms_notice(loaded)
    elif args.cmd == "load-weather":
        loaded = [import_source(str(f)) for f in sorted(WEATHER_DIR.glob("*.yaml"))]
        for src in loaded:
            reg.upsert(src)
            print(f"registered {src.id} ({len(src.endpoints)} endpoints)")
        _terms_notice(loaded)
    elif args.cmd == "load-catalog":
        from . import catalog

        sel = Selection(reg)
        entries = [sel.get(s.id) for s in catalog.load(args.category)]
        _enable(sel, entries, args.accept_terms)
    elif args.cmd == "select":
        from . import tui

        try:
            import curses  # noqa: F401
        except ImportError:  # e.g. Windows without windows-curses
            sys.exit("the terminal client needs curses (on Windows: pip install windows-curses); "
                     "or use `nectre-gate sources list`, `sources info <id>` and `sources enable <id>` instead")
        app = tui.run(Selection(reg))
        if app.saved:
            on, off = app.saved
            print(f"saved: {len(on)} enabled, {len(off)} disabled")
            for e in on:
                print(f"  + {e.id} ({e.level})")
            for e in off:
                print(f"  - {e.id}")
            print(f"{len(reg.all())} sources now served by `nectre-gate serve`")
        else:
            print("no changes saved")
    elif args.cmd == "sources":
        _sources(args, reg)
    elif args.cmd == "catalog":
        from . import catalog

        total_s = total_e = 0
        for cat in catalog.categories():
            srcs = catalog.load(cat)
            n = sum(len(x.endpoints) for x in srcs)
            total_s, total_e = total_s + len(srcs), total_e + n
            print(f"{cat} ({len(srcs)} sources, {n} endpoints)")
            for x in srcs:
                print(f"  {x.id:28} {len(x.endpoints):3}  {x.licence}")
        print(f"total: {total_s} sources, {total_e} endpoints")
    elif args.cmd == "check":
        from . import catalog

        srcs = catalog.load(args.category) if args.category else catalog.all_bundled()
        if args.sources:
            srcs = [x for x in srcs if x.id in set(args.sources)]
        rows = catalog.check(srcs)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{'OK  ' if r['ok'] else 'FAIL'} {r['endpoint']:48} {r['ms']:6} ms  {r['items']:5} items  {r['note']}")
        ok = sum(r["ok"] for r in rows)
        print(f"{ok}/{len(rows)} endpoints returned data", file=sys.stderr)
        if ok < len(rows):
            sys.exit(1)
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
        off = DisabledFinder(reg).search(args.question)
        if off:
            print("\nNot enabled, but a better match:")
            for d in off:
                print(f"  {d['source']} ({d['terms']}): {d['summary']}")
                for r in d["restrictions"]:
                    print(f"    restriction: {r}")
                print(f"    {d['enable_with']}")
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
