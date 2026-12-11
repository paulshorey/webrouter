"""Run independent venue, calendar, and event discovery passes around Houston."""

from __future__ import annotations

import argparse
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from common import RESULTS

from .records import HOUSTON, SourceResult, build_catalog, in_window, point, public_url
from .sources import calendar_source, hostname, many, municipal_venues, osm_source, ticketmaster_source, web_search

DEFAULT_CONFIG = Path(__file__).with_name("houston.json")


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--start", type=date.fromisoformat, default=datetime.now(HOUSTON).date())
    parser.add_argument("--days", type=positive, default=30)
    parser.add_argument("--source", action="append", help="only this named calendar, repeatable")
    parser.add_argument("--pages-per-calendar", type=positive, default=35)
    parser.add_argument("--ticketmaster-pages", type=positive, default=8, choices=range(1, 11))
    parser.add_argument("--search-results", type=positive, default=8)
    parser.add_argument("--search-provider", action="append", choices=["exa-mcp", "parallel-mcp", "you-mcp"])
    parser.add_argument("--venue-calendars", type=int, default=8,
                        help="number of additional OpenStreetMap venue websites to check, 0 disables")
    parser.add_argument("--workers", type=positive, default=6)
    parser.add_argument("--timeout", type=positive, default=12)
    parser.add_argument("--browser", action="store_true", help="try local Chromium on eligible calendars")
    parser.add_argument("--skip-search", action="store_true")
    parser.add_argument("--skip-osm", action="store_true")
    parser.add_argument("--skip-ticketmaster", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.venue_calendars < 0:
        parser.error("--venue-calendars must be zero or positive")
    try:
        config = json.loads(args.config.read_text())
        if not point(*config["center"]) or not 0 < config["radius_miles"] <= 100:
            raise ValueError("expected a valid center and radius_miles between 0 and 100")
        if len({entry["name"] for entry in config["sources"]}) != len(config["sources"]):
            raise ValueError("duplicate source names")
        entries = config["sources"] + config.get("venue_layers", [])
        for url in [entry["url"] for entry in entries] + many(config["overpass"]):
            if not public_url(url):
                raise ValueError("sources require an HTTP or HTTPS URL")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"invalid config: {exc}")
    if args.source:
        selected = set(args.source)
        missing = selected - {entry["name"] for entry in config["sources"]}
        if missing:
            parser.error(f"unknown source(s): {', '.join(sorted(missing))}")
        config["sources"] = [entry for entry in config["sources"] if entry["name"] in selected]
    return args, config


def in_radius(pair, center, radius):
    if not pair:
        return True
    lat, lon = map(math.radians, pair)
    origin_lat, origin_lon = map(math.radians, center)
    a = math.sin((lat - origin_lat) / 2) ** 2
    a += math.cos(lat) * math.cos(origin_lat) * math.sin((lon - origin_lon) / 2) ** 2
    return 3958.76 * 2 * math.asin(min(1, math.sqrt(a))) <= radius


def venue_calendars(osm: SourceResult, config: dict, limit: int):
    seen = {hostname(source["url"]) for source in config["sources"]}
    if not limit:
        return [], False
    candidates = sorted(osm.venues, key=lambda row: row[0].name.casefold())
    found = []
    for venue, _ in candidates:
        if not venue.website or (host := hostname(venue.website)) in seen:
            continue
        if len(found) == limit:
            return found, True
        seen.add(host)
        found.append({
            "name": f"Venue: {venue.name}", "url": venue.website, "city": venue.city,
            "detail_pattern": r"/(?:event|events|calendar|shows|upcoming-events)(?:/|$)",
            "discovered": True,
            "venue": {"name": venue.name, "address": venue.address, "website": venue.website,
                      "category": venue.category, "coordinates": venue.coordinates},
        })
    return found, False


def execute(args, config, end):
    start = args.start
    results = []

    def read_calendar(source):
        return calendar_source(source, start, end, args.timeout, args.pages_per_calendar, args.browser)

    def collect(action, name, *params):
        # A source failure should leave a coverage row and allow independent work to finish.
        try:
            return action(*params)
        except Exception as exc:
            result = SourceResult(name, status="failed")
            result.fail(name, exc)
            return result

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(collect, read_calendar, src["name"], src) for src in config["sources"]]
        jobs.extend(pool.submit(collect, municipal_venues, src["name"], src, args.timeout)
                    for src in config.get("venue_layers", []))
        osm = None if args.skip_osm else pool.submit(collect, osm_source, "OpenStreetMap", config, args.timeout)
        if not args.skip_ticketmaster and os.environ.get("TICKETMASTER_API_KEY"):
            jobs.append(pool.submit(collect, ticketmaster_source, "Ticketmaster",
                                    config, start, end, args.ticketmaster_pages))
        else:
            results.append(SourceResult("Ticketmaster", status=(
                "skipped_by_request" if args.skip_ticketmaster else "skipped_missing_credentials")))
        if not args.skip_search:
            for query in config.get("search_queries", []):
                for provider in args.search_provider or ["exa-mcp", "parallel-mcp"]:
                    jobs.append(pool.submit(collect, web_search, f"Search via {provider}",
                                            f"{query}. Look for calendars or events {start} through {end - timedelta(days=1)}.",
                                            provider, args.timeout, args.search_results))
        if osm:
            osm_result = osm.result()
            results.append(osm_result)
            sources, truncated = venue_calendars(osm_result, config, args.venue_calendars)
            jobs.extend(pool.submit(collect, read_calendar, src["name"], src) for src in sources)
            if truncated:
                results.append(SourceResult("Discovered venue calendars", status="capped", truncated=True))
        else:
            results.append(SourceResult("OpenStreetMap", status="skipped_by_request"))
        results.extend(job.result() for job in jobs)

    outside_radius = 0
    for result in results:
        selected = []
        for event in result.events:
            if event.venue and not in_radius(event.venue.coordinates, config["center"], config["radius_miles"]):
                outside_radius += 1
            else:
                selected.append(event)
        result.events = selected
        result.venues = [row for row in result.venues if in_radius(row[0].coordinates, config["center"], config["radius_miles"])]
    return results, outside_radius


def collect_leads(results):
    leads = {}
    for result in results:
        for lead in result.leads:
            key = lead["url"]
            group = leads.setdefault(key, {"url": key, "observations": []})
            for field in ("title", "kind"):
                if field in lead:
                    group.setdefault(field, lead[field])
            group["observations"].append({k: v for k, v in lead.items() if k not in {"url", "title"}})
    return list(leads.values())


def run(args, config):
    run_at = datetime.now(timezone.utc)
    end = args.start + timedelta(days=args.days)
    results, outside_radius = execute(args, config, end)
    events, venues = build_catalog(results, args.start, end)
    leads = collect_leads(results)
    reports = []
    for result in results:
        event_count = sum(in_window(event, args.start, end) for event in result.events)
        reports.append({
            "source": result.source, "target": result.target, "status": result.status, "capped": result.truncated,
            "requests": result.requests, "event_observations_in_window": event_count,
            "venue_observations": len(result.venues), "lead_observations": len(result.leads),
            "routed_cost_usd": result.routed_cost_usd, "unpriced_calls": result.unpriced_calls,
            "errors": result.failures,
            **({"data_timestamp": result.data_timestamp} if result.data_timestamp else {}),
        })
    unique = {}
    for rows, label in ((events, "events"), (venues, "venues")):
        for row in rows:
            sources = {item["source"] for item in row["sources"]}
            for source in sources:
                counters = unique.setdefault(source, {"events": 0, "venues": 0, "exclusive_events": 0, "exclusive_venues": 0})
                counters[label] += 1
                counters[f"exclusive_{label}"] += len(sources) == 1
    coverage = {
        "started_at": run_at.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        "window": {"start": args.start.isoformat(), "end_exclusive": end.isoformat(), "timezone": HOUSTON.key},
        "center": config["center"], "radius_miles": config["radius_miles"],
        "counts": {"events": len(events), "venues": len(venues), "leads": len(leads), "events_outside_radius": outside_radius},
        "sources": reports, "unique_by_source": unique,
        "osm_attribution": "© OpenStreetMap contributors, ODbL: https://www.openstreetmap.org/copyright",
    }
    out = args.output_dir or RESULTS / f"houston-{run_at:%Y%m%dT%H%M%SZ}-{uuid4().hex[:6]}"
    out.mkdir(parents=True, exist_ok=False)
    for name, payload in (("events", events), ("venues", venues), ("leads", leads), ("coverage", coverage)):
        (out / f"{name}.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(events)} dated events, {len(venues)} venues, {len(leads)} leads")
    print(f"Results: {out}")
    print(f"Coverage: {sum(row['status'] != 'ok' or row['capped'] for row in reports)} source runs had gaps or limits")
    return 0 if events or venues or leads else 1


def main():
    args, config = options()
    raise SystemExit(run(args, config))


if __name__ == "__main__":
    main()
