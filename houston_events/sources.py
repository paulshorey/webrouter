"""Source adapters for public calendars, venue data, ticketing, and discovery."""

from __future__ import annotations

import json
import math
import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timezone
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import recurring_ical_events
from bs4 import BeautifulSoup
from icalendar import Calendar
from web_router import WebRouter

from .records import HOUSTON, Event, Evidence, SourceResult, Venue, address_key, clean, in_window, norm, observed_time, point, public_url

MAX_BYTES = 8 * 1024 * 1024


def hostname(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


class PublisherRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public_url(newurl) or hostname(newurl) != hostname(req.full_url):
            raise URLError("Redirect outside publisher domain")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, timeout: float) -> bytes:
    request = Request(url, headers={"User-Agent": "HoustonEventDiscovery/0.1"})
    with build_opener(PublisherRedirects()).open(request, timeout=timeout) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("Response exceeds size limit")
    return body


def many(value):
    if isinstance(value, list):
        return value
    return [value] if value is not None else []


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def types(node: dict) -> list[str]:
    return [t.rsplit("/", 1)[-1].rsplit(":", 1)[-1] for t in many(node.get("@type")) if isinstance(t, str)]


def location(node: dict, fallback: Venue | None, page_url: str, onsite_rooms: frozenset[str]) -> Venue | None:
    name = clean(node.get("name"))
    address = node.get("address")
    address = address if isinstance(address, dict) else {"streetAddress": address}
    street = clean(address.get("streetAddress"))
    city = clean(address.get("addressLocality"))
    website = public_url(node.get("url"), page_url)
    geo = node.get("geo") if isinstance(node.get("geo"), dict) else {}
    coordinates = point(geo.get("latitude"), geo.get("longitude"))
    if not node:
        return fallback
    if fallback:
        same_name = name and (norm(name) == norm(fallback.name) or norm(name) in onsite_rooms)
        same_street = street and address_key(street) == address_key(fallback.address)
        no_conflict = (not street or not fallback.address or same_street) and (
            not city or not fallback.city or norm(city) == norm(fallback.city))
        if not (no_conflict and (same_name or same_street)):
            fallback = None
    fallback = fallback or Venue("")
    if not (name := name or fallback.name or street):
        return None
    return Venue(name, street or fallback.address, city or fallback.city, website or fallback.website,
                 fallback.category, coordinates or fallback.coordinates)


def ticketweb_listing(soup, evidence: Evidence, fallback: Venue, default_city: str):
    """Read White Oak's public listings when their full date is present in the ticket URL."""
    for card in soup.select(".tw-section"):
        link = card.select_one(".tw-name a[href]")
        room = card.select_one(".tw-venue-name")
        if not link or not room:
            continue
        title = clean(link.get_text(" "))
        ticket_url = public_url(link["href"], evidence.url)
        if not ticket_url or hostname(ticket_url) != "ticketmaster.com":
            continue
        date_match = re.search(r"-(\d{2})-(\d{2})-(\d{4})/event/([^/]+)/?$", urlsplit(ticket_url).path)
        time_match = re.search(r"(\d{1,2}:\d{2})\s*(AM|PM)\s*$", link.get("aria-label", ""), re.I)
        if not title or not date_match:
            continue
        month, day, year, event_id = date_match.groups()
        begin = f"{year}-{month}-{day}"
        if time_match:
            try:
                begin += "T" + datetime.strptime(" ".join(time_match.groups()).upper(), "%I:%M %p").time().isoformat()
            except ValueError:
                continue
        if not (start := observed_time(begin)):
            continue
        name = clean(room.get_text(" "))
        if not name:
            continue
        venue = replace(fallback, name=name) if name.startswith(fallback.name) else Venue(name, city=default_city)
        status = "cancelled" if "cancelled" in title.casefold() or "canceled" in title.casefold() else ""
        yield Event(title, start, "", venue, replace(evidence, external_id=event_id),
                    status, evidence.url, ticket_url)


def parse_html(html: bytes | str, page_url: str, evidence: Evidence, fallback: Venue | None, default_city: str,
               listing: str = "", virtual_locations: tuple[str, ...] = (), onsite_rooms: tuple[str, ...] = ()):
    soup = BeautifulSoup(html, "html.parser")
    nodes = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            nodes.extend(objects(json.loads(script.get_text())))
        except (ValueError, RecursionError):
            continue
    refs = {}
    for node in nodes:
        node_id = clean(node.get("@id"))
        if node_id and (node_id not in refs or len(node) > len(refs[node_id])):
            refs[node_id] = node
    virtual_names = {norm(name) for name in virtual_locations}
    room_names = frozenset(norm(name) for name in onsite_rooms)
    events = []
    for node in nodes:
        if not any(t.endswith("Event") for t in types(node)):
            continue
        title = clean(node.get("name"))
        start = observed_time(clean(node.get("startDate")))
        if not title or not start:
            continue
        locations = []
        for place in many(node.get("location")):
            if isinstance(place, dict):
                locations.append(refs.get(clean(place.get("@id")), place) if len(place) == 1 else place)
            elif place_name := clean(place):
                locations.append({"name": place_name})
        physical = [n for n in locations if "VirtualLocation" not in types(n)
                    and norm(clean(n.get("name"))) not in virtual_names]
        attendance = clean(node.get("eventAttendanceMode")).rsplit("/", 1)[-1]
        source_status = clean(node.get("eventStatus")).rsplit("/", 1)[-1]
        online_only = attendance == "OnlineEventAttendanceMode" or source_status == "EventMovedOnline"
        online = online_only or attendance == "MixedEventAttendanceMode" or len(physical) < len(locations)
        if online_only or (online and not physical):
            venue = None
        else:
            venue = location(physical[0] if physical else {}, fallback, page_url, room_names)
            if venue and not venue.city:
                venue = replace(venue, city=default_city)
        url = public_url(node.get("url"), page_url) or page_url
        offers = [n for n in many(node.get("offers")) if isinstance(n, dict)]
        prices = []
        for offer in offers:
            value = offer.get("price")
            try:
                prices.append(float(value))
            except (TypeError, ValueError):
                pass
        free = node.get("isAccessibleForFree")
        if not isinstance(free, bool):
            free = all(p == 0 for p in prices) if prices and len(prices) == len(offers) else None
        ticket_url = next((u for o in offers if (u := public_url(o.get("url"), page_url))), "")
        status = {
            "EventScheduled": "scheduled", "EventCancelled": "cancelled", "EventPostponed": "postponed",
            "EventRescheduled": "rescheduled", "EventMovedOnline": "moved_online",
        }.get(source_status, "")
        source = replace(evidence, external_id=clean(node.get("@id")))
        events.append(Event(title, start, observed_time(clean(node.get("endDate"))), venue, source,
                            status, url, ticket_url, free, online))
    if listing == "ticketweb" and fallback:
        events.extend(ticketweb_listing(soup, evidence, fallback, default_city))
    links = list(dict.fromkeys(
        url for a in soup.select("a[href]") if (url := public_url(a["href"], page_url))
    ))
    return events, links


def parse_calendar(raw: bytes, start: date, end: date, evidence: Evidence, fallback: Venue | None, default_city: str):
    calendar = Calendar.from_ical(raw)
    lower, upper = (datetime.combine(d, time.min, HOUSTON) for d in (start, end))
    events = []
    for component in recurring_ical_events.of(calendar).between(lower, upper):
        title = clean(component.get("SUMMARY", ""))
        begins = component.decoded("DTSTART", None)
        if not title or not isinstance(begins, date):
            continue
        event_end = component.decoded("DTEND", None)
        status = {"CONFIRMED": "scheduled", "TENTATIVE": "tentative", "CANCELLED": "cancelled"}.get(
            clean(component.get("STATUS")), "")
        uid = clean(component.get("UID"))
        url = public_url(clean(component.get("URL")), evidence.url) or evidence.url
        label = clean(component.get("LOCATION"))
        venue = fallback or (Venue(label, city=default_city) if label else None)
        source = replace(evidence, external_id=uid)
        events.append(Event(title, observed_time(begins.isoformat()),
                            observed_time(event_end.isoformat()) if isinstance(event_end, date) else "",
                            venue, source, status, url))
    return events


@contextmanager
def local_browser(router, source, timeout):
    with router.open_browser(provider="local", timeout=max(30, timeout * 3)) as browser:
        browser.goto(source["url"], wait_until="domcontentloaded", timeout=timeout)
        for selector in source.get("click", []):
            browser.click(selector=selector, timeout=timeout)
        yield browser


def calendar_source(source: dict, start: date, end: date, timeout: float, page_limit: int, browser_enabled: bool):
    url = source["url"]
    result = SourceResult(source["name"], target=url)
    default_city = source.get("city", "Houston")
    default_venue = Venue(**{"city": default_city, **source["venue"]}) if source.get("venue") else None
    priority = 30 if source.get("official", True) else 10
    evidence = Evidence(result.source, url, "ical" if source.get("type") == "ical" else "publisher_html",
                        priority=priority)
    if default_venue:
        result.venues.append((default_venue, evidence))
    if source.get("type") == "ical":
        try:
            result.requests += 1
            result.events.extend(parse_calendar(fetch(url, timeout), start, end, evidence, default_venue, default_city))
            if not result.events:
                result.status = "no_events_in_window"
        except Exception as exc:
            result.fail(url, exc)
            result.status = "failed"
        return result

    detail_pattern = re.compile(source.get("detail_pattern", r"(?!)"))
    links: list[str] = []
    parsed = False

    def collect(raw, page, method):
        events, targets = parse_html(raw, page, replace(evidence, url=page, method=method),
                                     default_venue, default_city, source.get("listing", ""),
                                     source.get("virtual_locations", ()), source.get("onsite_rooms", ()))
        result.events.extend(events)
        links.extend(target for target in targets if hostname(target) == hostname(url)
                     and detail_pattern.search(urlsplit(target).path))

    with WebRouter(router=None) as router:
        if not source.get("click"):
            try:
                result.requests += 1
                collect(fetch(url, timeout), url, "publisher_html")
                parsed = True
            except Exception as exc:
                result.fail(url, exc)
        if (not result.events and not links and browser_enabled) or (source.get("click") and browser_enabled):
            try:
                result.requests += 1
                with local_browser(router, source, timeout) as browser:
                    doc = browser.read(format="html", timeout=timeout)
                    if hostname(doc.url) != hostname(url):
                        raise ValueError("Browser navigated outside publisher domain")
                    collect(doc.content, doc.url, "browser_html")
                parsed = True
            except Exception as exc:
                result.fail(url, exc)
        if source.get("click") and not browser_enabled:
            result.status = "skipped_browser_disabled"
            return result

        details = [link for link in dict.fromkeys(links) if link != url]
        result.truncated = len(details) > page_limit
        for link in details[:page_limit]:
            try:
                result.requests += 1
                collect(fetch(link, timeout), link, "publisher_html")
            except Exception as exc:
                result.fail(link, exc)

    if not parsed:
        result.status = "failed"
    elif not result.events:
        result.status = "no_structured_events"
        result.leads.append({"source": result.source, "url": url, "kind": "calendar_needs_adapter"})
    elif result.failures:
        result.status = "partial"
    elif not any(in_window(event, start, end) for event in result.events):
        result.status = "no_events_in_window"
    return result


def osm_source(config: dict, timeout: float) -> SourceResult:
    result = SourceResult("OpenStreetMap")
    lat, lon = config["center"]
    lat_delta = config["radius_miles"] / 69.0
    lon_delta = lat_delta / max(0.1, math.cos(math.radians(lat)))
    box = f"({lat-lat_delta:.5f},{lon-lon_delta:.5f},{lat+lat_delta:.5f},{lon+lon_delta:.5f})"
    # Small tag groups finish more reliably on public Overpass instances.
    groups = {
        "performance and arts": {"amenity": ("arts_centre", "cinema", "community_centre", "events_venue", "theatre")},
        "community and nightlife": {"amenity": ("conference_centre", "exhibition_centre", "library", "nightclub", "social_centre")},
        "sports and museums": {"leisure": ("stadium", "sports_centre"), "tourism": ("gallery", "museum")},
        "live music": {"live_music": ("yes",)},
    }
    elements = {}
    timestamps = []
    complete_groups = 0
    for group, categories in groups.items():
        selectors = "".join(f'nwr{box}["{key}"="{value}"]["name"];'
                            for key, values in categories.items() for value in values)
        query = f"[out:json][timeout:{round(timeout)}];({selectors});out center;"
        for url in many(config["overpass"]):
            try:
                result.requests += 1
                payload = json.loads(fetch(url + "?" + urlencode({"data": query}), timeout + 5))
                rows = payload["elements"]
                if not isinstance(rows, list):
                    raise ValueError("Invalid Overpass elements")
                for row in rows:
                    elements[(row["type"], row["id"])] = row
                if stamp := clean(payload.get("osm3s", {}).get("timestamp_osm_base")):
                    timestamps.append(stamp)
                if payload.get("remark"):
                    raise ValueError("Overpass returned a partial result")
                complete_groups += 1
                break
            except Exception as exc:
                result.fail(f"{group}: {url}", exc)

    result.data_timestamp = min(timestamps, default="")
    if complete_groups != len(groups):
        result.status = "partial" if complete_groups or elements else "failed"
        result.truncated = True
    elif result.failures:
        result.status = "recovered"
    elif not elements:
        result.status = "empty"
    for item in elements.values():
        tags = item.get("tags", {})
        if tags.get("access") in {"private", "no"} or not (name := clean(tags.get("name"))):
            continue
        center = item.get("center", item)
        street = clean(" ".join(tags.get(k, "") for k in ("addr:housenumber", "addr:street")))
        category = next((clean(tags[k]) for k in ("amenity", "leisure", "tourism") if tags.get(k)), "live_music")
        website = public_url(tags.get("contact:website") or tags.get("website"))
        source_url = f"https://www.openstreetmap.org/{item['type']}/{item['id']}"
        venue = Venue(name, street, clean(tags.get("addr:city")), website, category,
                      point(center.get("lat"), center.get("lon")))
        result.venues.append((venue, Evidence(result.source, source_url, "overpass", priority=5)))
    return result



def municipal_venues(source: dict, timeout: float) -> SourceResult:
    """Read the city's public point layer without requesting unrelated contact fields."""
    base = source["url"].rstrip("/")
    result = SourceResult(source["name"], target=base)
    fields = f"OBJECTID,{source['name_field']},ADDRESS"
    params = {"where": "1=1", "outFields": fields, "outSR": 4326, "f": "geojson",
              "resultRecordCount": 500, "orderByFields": "OBJECTID"}
    for offset in range(0, 2500, 500):
        try:
            result.requests += 1
            url = f"{base}/query?" + urlencode({**params, "resultOffset": offset})
            payload = json.loads(fetch(url, timeout))
            rows = payload["features"]
            for feature in rows:
                item = feature["properties"]
                if not (name := clean(item.get(source["name_field"]))):
                    continue
                geometry = feature.get("geometry") or {}
                xy = geometry.get("coordinates", []) if geometry.get("type") == "Point" else []
                coordinates = point(xy[1], xy[0]) if len(xy) >= 2 else None
                venue = Venue(name, clean(item.get("ADDRESS")), "Houston", category=source["category"],
                              coordinates=coordinates)
                object_id = str(item["OBJECTID"])
                result.venues.append((venue, Evidence(result.source, base, "municipal_gis", object_id, 15)))
            if len(rows) < 500 and not payload.get("exceededTransferLimit"):
                break
        except Exception as exc:
            result.fail(base, exc)
            result.status = "partial" if result.venues else "failed"
            break
    else:
        result.truncated = True
    if not result.venues and result.status == "ok":
        result.status = "empty"
    return result


def ticketmaster_source(config: dict, start: date, end: date, pages: int) -> SourceResult:
    result = SourceResult("Ticketmaster", target="ticketmaster.events.search")
    lat, lon = config["center"]
    lower, upper = (datetime.combine(d, time.min, HOUSTON).astimezone(timezone.utc) for d in (start, end))
    params = {
        "geoPoint": geohash(lat, lon), "radius": config["radius_miles"], "unit": "miles",
        "countryCode": "US", "startDateTime": lower.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": upper.strftime("%Y-%m-%dT%H:%M:%SZ"), "size": 100, "sort": "date,asc",
    }
    with WebRouter(router=None) as router:
        for page in range(pages):
            try:
                result.requests += 1
                payload = router.call_vendor("ticketmaster.events.search", {**params, "page": page}).data
                result.events.extend(ticketmaster_events(payload))
                total_pages = payload.get("page", {}).get("totalPages", 0)
                if page + 1 >= total_pages:
                    break
                result.truncated = page + 1 == pages
            except Exception as exc:
                result.fail("ticketmaster.events.search", exc)
                result.status = "partial" if result.events else "failed"
                break
    return result


def geohash(lat: float, lon: float) -> str:
    """Encode the search origin for Ticketmaster's geoPoint parameter."""
    intervals = [[-180.0, 180.0], [-90.0, 90.0]]
    coordinates = (lon, lat)
    alphabet = "0123456789bcdefghjkmnpqrstuvwxyz"
    out = ""
    bucket = 0
    for bit in range(40):
        low, high = intervals[bit % 2]
        middle = (low + high) / 2
        upper = coordinates[bit % 2] >= middle
        intervals[bit % 2] = [middle, high] if upper else [low, middle]
        bucket = 2 * bucket + upper
        if bit % 5 == 4:
            out += alphabet[bucket]
            bucket = 0
    return out


def ticketmaster_events(payload: dict):
    for entry in payload.get("_embedded", {}).get("events", []):
        title, url = clean(entry.get("name")), public_url(entry.get("url"))
        dates = entry.get("dates", {})
        first = dates.get("start", {})
        local_date, local_time = clean(first.get("localDate")), clean(first.get("localTime"))
        begins = clean(first.get("dateTime")) or (f"{local_date}T{local_time}" if local_date and local_time else local_date)
        start = observed_time(begins)
        if not title or not url or not start:
            continue
        venue = None
        for row in entry.get("_embedded", {}).get("venues", []):
            if name := clean(row.get("name")):
                geo = row.get("location", {})
                venue = Venue(name, clean(row.get("address", {}).get("line1")), clean(row.get("city", {}).get("name")),
                              coordinates=point(geo.get("latitude"), geo.get("longitude")))
                break
        status = {"onsale": "scheduled", "offsale": "scheduled", "canceled": "cancelled", "cancelled": "cancelled",
                  "postponed": "postponed", "rescheduled": "rescheduled"}.get(dates.get("status", {}).get("code"), "")
        evidence = Evidence("Ticketmaster", url, "ticketmaster_api", clean(entry.get("id")), 20)
        yield Event(title, start, observed_time(clean(dates.get("end", {}).get("dateTime"))),
                    venue, evidence, status, url, url)


def web_search(query: str, provider: str, timeout: float, cap: int) -> SourceResult:
    result = SourceResult(f"Search via {provider}", target=query)
    try:
        result.requests += 1
        with WebRouter(router=None) as router:
            response = router.search(query, provider=provider, max_results=cap, timeout=timeout, data_apis=False)
        result.routed_cost_usd = response.cost_usd
        result.unpriced_calls = int(response.cost_usd is None)
        result.leads = [
            {"source": result.source, "provider": response.provider, "kind": "search_result",
             "query": query, "title": row.title, "url": url}
            for row in response.results if (url := public_url(row.url))]
        result.truncated = len(response.results) >= cap
        if not result.leads:
            result.status = "empty"
    except Exception as exc:
        result.fail(query, exc)
        result.status = "failed"
        result.unpriced_calls = 1
    return result
