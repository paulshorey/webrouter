import json
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from houston_events.records import Evidence, Event, SourceResult, Venue, build_catalog
from houston_events.sources import calendar_source, parse_calendar, parse_html, ticketmaster_source

START = date(2026, 12, 10)
END = date(2026, 12, 17)
URL = "https://calendar.example.org/december/"
PUBLISHER = Evidence("Organizer", URL, "publisher_html", priority=30)
TICKETS = Evidence("Tickets", "https://tickets.example.org/123", "ticketing", priority=20)
ROOM = Venue("Main Hall", "100 Main Street", "Houston")


class CatalogTest(unittest.TestCase):
    def test_deduplicates_same_performance_and_retains_conflicting_report(self):
        same_room = Venue("main hall", "100 Main St.", "Houston")
        result = SourceResult("combined", [
            Event("Local Concert", "2026-12-12T18:00:00-06:00", "", ROOM, PUBLISHER, "cancelled"),
            Event("Local concert", "2026-12-12T18:00:00-06:00", "", same_room, TICKETS, "scheduled",
                  ticket_url=TICKETS.url),
            Event("Local Concert", "2026-12-12T20:00:00-06:00", "", ROOM, PUBLISHER),
        ])
        events, venues = build_catalog([result], START, END)
        self.assertEqual(len(events), 2)
        self.assertEqual(len(venues), 1)
        self.assertEqual(venues[0]["event_count"], 2)
        self.assertEqual(events[0]["status"], "cancelled")
        self.assertEqual(events[0]["reported_statuses"], ["cancelled", "scheduled"])
        self.assertEqual(events[0]["ticket_url"], TICKETS.url)
        self.assertEqual(len(events[0]["sources"]), 2)

    def test_different_rooms_remain_separate_and_candidates_are_labeled(self):
        results = [SourceResult("venues", [
            Event("Jazz", "2026-12-12T18:00:00-06:00", "", ROOM, PUBLISHER),
            Event("Jazz", "2026-12-12T18:00:00-06:00", "", Venue("Studio", ROOM.address, ROOM.city), PUBLISHER),
        ], [(Venue("Neighborhood Library", city="Houston"), PUBLISHER)])]
        events, venues = build_catalog(results, START, END)
        self.assertEqual(len(events), 2)
        self.assertEqual({(v["name"], v["classification"]) for v in venues}, {
            ("Main Hall", "observed_host"), ("Studio", "observed_host"), ("Neighborhood Library", "potential_host"),
        })

    def test_includes_overlapping_exhibition_but_excludes_event_ending_at_window_start(self):
        events, _ = build_catalog([SourceResult("Organizer", [
            Event("Exhibition", "2026-12-02", "2026-12-11", ROOM, PUBLISHER),
            Event("Closed", "2026-12-02", "2026-12-10", ROOM, PUBLISHER),
            Event("Outside", "2026-12-17", "", ROOM, PUBLISHER),
        ])], START, END)
        self.assertEqual([e["title"] for e in events], ["Exhibition"])


class AdaptersTest(unittest.TestCase):
    def test_publisher_uses_explicit_event_date_and_resolves_place_reference(self):
        nodes = {"@graph": [
            {"@type": "ItemList", "name": "Calendar"},
            {"@type": "https://schema.org/MusicEvent", "name": "Jazz", "startDate": "2026-12-13T01:00:00Z",
             "location": {"@id": "#place"}, "url": "/jazz", "isAccessibleForFree": True},
            {"@type": "Place", "@id": "#place", "name": "Main Hall", "address": {
                "streetAddress": "100 Main St", "addressLocality": "Houston"}},
        ]}
        page = f'<script type="application/ld+json">{json.dumps(nodes)}</script><a href="/next">Next</a>'
        events, links = parse_html(page, URL, PUBLISHER, None, "Houston")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].start, "2026-12-12T19:00:00-06:00")
        self.assertEqual(events[0].venue.address, "100 Main St")
        self.assertTrue(events[0].is_free)
        self.assertEqual(events[0].url, "https://calendar.example.org/jazz")
        self.assertEqual(links, ["https://calendar.example.org/next"])

    def test_ical_expands_occurrences_respects_exclusion_and_preserves_dates(self):
        raw = "\r\n".join((
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Local Fixture//EN",
            "BEGIN:VEVENT", "UID:repeat", "SUMMARY:Writing Group", "DTSTART;VALUE=DATE:20261210",
            "RRULE:FREQ=DAILY;COUNT=4", "EXDATE;VALUE=DATE:20261211", "END:VEVENT", "END:VCALENDAR", "",
        )).encode()
        events = parse_calendar(raw, START, END, PUBLISHER, ROOM, "Houston")
        self.assertEqual([e.start for e in events], ["2026-12-10", "2026-12-12", "2026-12-13"])
        self.assertTrue(all(e.evidence.external_id == "repeat" for e in events))

    @patch("houston_events.sources.fetch")
    def test_calendar_details_are_same_publisher_and_bounded(self, fetch):
        fetch.return_value = (b'<a href="/event/one">one</a><a href="/event/two">two</a>'
                              b'<a href="https://other.example.org/event/three">three</a>')
        result = calendar_source({"name": "Organizer", "url": URL, "detail_pattern": "^/event/"},
                                 START, END, 2, 1, False)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [URL, "https://calendar.example.org/event/one"])
        self.assertTrue(result.truncated)
        self.assertEqual(result.status, "no_structured_events")

    @patch("houston_events.sources.WebRouter")
    def test_ticketmaster_uses_geo_and_window_and_pages_with_continuation(self, factory):
        router = factory.return_value.__enter__.return_value
        router.call_vendor.side_effect = [
            SimpleNamespace(data={"page": {"totalPages": 3}}),
            SimpleNamespace(data={"page": {"totalPages": 3}}),
        ]
        result = ticketmaster_source({"center": [29.7604, -95.3698], "radius_miles": 30}, START, END, 2)
        self.assertEqual(result.requests, 2)
        self.assertTrue(result.truncated)
        params = [call.args[1] for call in router.call_vendor.call_args_list]
        self.assertEqual([p["page"] for p in params], [0, 1])
        self.assertEqual(params[0]["startDateTime"], "2026-12-10T06:00:00Z")
        self.assertEqual(len(params[0]["geoPoint"]), 8)

    def test_ticketweb_listing_requires_explicit_year(self):
        page = '''
        <div class="tw-section"><div class="tw-name"><a href="https://www.ticketmaster.com/show-12-19-2026/event/7"
        aria-label="Show | 19 December 9:30 PM">Show</a></div>
        <span class="tw-venue-name">Main Hall Upstairs</span></div>
        <div class="tw-section"><div class="tw-name"><a href="https://www.ticketmaster.com/show/event/8">Ambiguous</a></div>
        <span class="tw-venue-name">Main Hall</span></div>
        '''
        events, _ = parse_html(page, URL, PUBLISHER, ROOM, "Houston", "ticketweb")
        self.assertEqual([(e.start, e.venue.name, e.evidence.external_id) for e in events],
                         [("2026-12-19T21:30:00-06:00", "Main Hall Upstairs", "7")])


if __name__ == "__main__":
    unittest.main()
