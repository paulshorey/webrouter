"""Normalize source observations into a catalog without discarding provenance."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

HOUSTON = ZoneInfo("America/Chicago")


def clean(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def norm(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", value.encode("ascii", "ignore").decode()))


def address_key(address: str) -> str:
    parts = norm(address).split()
    abbreviations = {"street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd",
                     "drive": "dr", "lane": "ln", "north": "n", "south": "s", "east": "e", "west": "w"}
    return " ".join(abbreviations.get(part, part) for part in parts)


def public_url(value: object, base: str = "") -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        parts = urlsplit(urljoin(base, value.strip()))
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
            return urlunsplit(parts._replace(fragment=""))
    except ValueError:
        pass
    return ""


def observed_time(value: str) -> str:
    """Return Houston-local ISO seconds, or an ISO date when the time is unknown."""
    if not value:
        return ""
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (dt.astimezone(HOUSTON) if dt.tzinfo else dt.replace(tzinfo=HOUSTON)).isoformat(timespec="seconds")
    except ValueError:
        return ""


def stable_id(kind: str, *parts: str) -> str:
    return f"{kind}-" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def point(lat: object, lon: object) -> tuple[float, float] | None:
    try:
        pair = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    return pair if -90 <= pair[0] <= 90 and -180 <= pair[1] <= 180 else None


@dataclass(frozen=True)
class Evidence:
    source: str
    url: str
    method: str
    external_id: str = ""
    priority: int = 0

    def export(self) -> dict:
        return {"source": self.source, "url": self.url, "method": self.method,
                **({"external_id": self.external_id} if self.external_id else {})}


@dataclass(frozen=True)
class Venue:
    name: str
    address: str = ""
    city: str = ""
    website: str = ""
    category: str = ""
    coordinates: tuple[float, float] | None = None


@dataclass(frozen=True)
class Event:
    title: str
    start: str
    end: str
    venue: Venue | None
    evidence: Evidence
    status: str = ""
    url: str = ""
    ticket_url: str = ""
    is_free: bool | None = None
    online: bool = False


@dataclass
class SourceResult:
    source: str
    events: list[Event] = field(default_factory=list)
    venues: list[tuple[Venue, Evidence]] = field(default_factory=list)
    leads: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)
    status: str = "ok"
    truncated: bool = False
    requests: int = 0
    routed_cost_usd: float | None = None
    unpriced_calls: int = 0
    target: str = ""
    data_timestamp: str = ""

    def fail(self, target: str, exc: Exception) -> None:
        # Exception messages from authenticated APIs can contain request credentials.
        detail = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        self.failures.append({"target": target, "error": type(exc).__name__,
                              **({"http_status": detail} if isinstance(detail, int) else {})})


def venue_parts(venue: Venue) -> tuple[str, str, str]:
    name = norm(venue.name)
    address = address_key(venue.address)
    # A named room's street address may be missing even on a first-party listing.
    # ZIP/city are not embedded in the street field since publishers vary in formatting.
    return name, address, norm(venue.city)


def source_list(evidence: list[Evidence]) -> list[dict]:
    return [entry.export() for entry in dict.fromkeys(evidence)]


def in_window(event: Event, start: date, end: date) -> bool:
    lower, upper = start.isoformat(), end.isoformat()
    return bool(event.start and event.start[:10] < upper and (
        event.start[:10] >= lower or event.end[:19] > lower + "T00:00:00"
    ))


def build_catalog(results: list[SourceResult], start: date, end: date) -> tuple[list[dict], list[dict]]:
    observations = [event for result in results for event in result.events if in_window(event, start, end)]
    entries = [entry for result in results for entry in result.venues]
    entries.extend((event.venue, event.evidence) for event in observations if event.venue)
    by_name: dict[str, set[tuple[str, str, str]]] = {}
    for venue, _ in entries:
        name, street, city = venue_parts(venue)
        if street and city:
            by_name.setdefault(name, set()).add((name, street, city))

    def venue_id(venue: Venue) -> str:
        name, street, city = venue_parts(venue)
        matches = [key for key in by_name.get(name, ()) if (not street or key[1] == street)
                   and (not city or key[2] == city)]
        if len(matches) == 1:
            return stable_id("venue", *matches[0])
        return stable_id("venue", name, street, city)

    venues_by_id: dict[str, dict] = {}
    for venue, evidence in sorted(entries, key=lambda entry: -entry[1].priority):
        identity = venue_id(venue)
        record = venues_by_id.setdefault(identity, {"id": identity, "name": venue.name, "sources": [], "event_count": 0})
        for key in ("address", "city", "website", "category", "coordinates"):
            value = getattr(venue, key)
            if value and key not in record:
                record[key] = value
        record["sources"].append(evidence)

    event_groups: dict[str, list[Event]] = {}
    for event in observations:
        location = venue_id(event.venue) if event.venue else ""
        source_key = event.evidence.external_id or event.url or event.evidence.url
        # Require a physical venue and a known time for cross-publisher deduplication.
        key = (norm(event.title), event.start, location) if location and len(event.start) > 10 else (
            norm(event.title), event.start, location, event.evidence.source, source_key)
        event_groups.setdefault(stable_id("event", *key), []).append(event)

    events = []
    for identity, group in event_groups.items():
        group.sort(key=lambda event: -event.evidence.priority)
        primary = group[0]
        location = venue_id(primary.venue) if primary.venue else None
        if location:
            venues_by_id[location]["event_count"] += 1
        record = {"id": identity, "title": primary.title, "start": primary.start, "venue_id": location,
                  "online": primary.online, "sources": source_list([event.evidence for event in group])}
        for key in ("end", "url", "ticket_url", "status", "is_free"):
            value = next((v for event in group if (v := getattr(event, key)) is not None and v != ""), None)
            if value is not None:
                record[key] = value
        statuses = sorted({event.status for event in group if event.status})
        if len(statuses) > 1:
            record["reported_statuses"] = statuses
        events.append(record)

    for record in venues_by_id.values():
        record["sources"] = source_list(record["sources"])
        record["classification"] = "observed_host" if record["event_count"] else "potential_host"
    return (sorted(events, key=lambda e: (e["start"], e["title"].casefold(), e["id"])),
            sorted(venues_by_id.values(), key=lambda v: (v["name"].casefold(), v["id"])))
