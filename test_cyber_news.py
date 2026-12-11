from datetime import UTC, datetime
import unittest

from cyber_news import article, canonical_url, coverage, incident_status, parse_feed


DATE = datetime(2026, 12, 10, tzinfo=UTC)


def report(title: str, host: str, path: str = "article"):
    return article(title, f"https://{host}/{path}", DATE, "test", "published")


class CoverageTests(unittest.TestCase):
    def test_collapses_copies_and_counts_additional_publisher_once(self):
        original = "North Valley Hospital reports ransomware attack"
        followup = "North Valley Hospital ransomware attack disrupts appointments"
        incidents = coverage([
            report(original, "northvalley.example"),
            report(original, "reprints.example"),
            report(followup, "regionalnews.example"),
            report(followup, "regionalnews.example", "another-edition"),
        ], {})
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["coverage_score"], 2)
        self.assertEqual(incidents[0]["publisher_count"], 3)
        self.assertEqual(incidents[0]["credited_publishers"], ["northvalley.example", "regionalnews.example"])

    def test_distinct_incidents_stay_apart_even_with_the_same_cve(self):
        cve = "CVE-2026-12345"
        incidents = coverage([
            report(f"Oak Pharmacy reports data breach linked to {cve}", "oak.example"),
            report(f"Elm University reports data breach linked to {cve}", "elm.example"),
        ], {cve: {"date_added": "2026-12-08"}})
        self.assertEqual(len(incidents), 2)
        for incident in incidents:
            self.assertEqual(incident["coverage_score"], 1)
            self.assertEqual(incident["statuses"], ["reported_compromise"])
            self.assertIn(cve, incident["known_exploited"])

    def test_claims_and_attempts_have_explicit_statuses(self):
        self.assertEqual(incident_status("Group claims ransomware attack on hospital", ""), "unverified")
        self.assertEqual(incident_status("Hospital blocked attempted ransomware attack", ""), "reported_attempt")
        self.assertEqual(incident_status("Vendor says bug is actively exploited", ""), "observed_exploitation")
        self.assertEqual(incident_status("Hospital reports ransomware attack", ""), "incident_reported")
        self.assertIsNone(incident_status("Vendor fixes critical vulnerability in update", ""))
        self.assertIsNone(incident_status("From Alpha to Beta: tracking cyberattacks and outages", ""))

    def test_same_organization_can_appear_under_different_headlines(self):
        first = report("Mélodie confirms data breach after group claims responsibility", "regionalnews.example")
        second = report("Melodie discloses cyber incident involving employee records", "press.example")
        other = report("Another Company discloses cyber incident involving patient records", "localnews.example")
        incidents = coverage([first, second, other], {})
        self.assertEqual([incident["coverage_score"] for incident in incidents], [2, 1])
        self.assertEqual(incidents[0]["statuses"], ["incident_reported", "reported_compromise"])

    def test_url_canonicalization_preserves_case_and_content_parameters(self):
        self.assertEqual(canonical_url("https://Example.org/Case?utm_medium=rss&id=A#section"),
                         "https://example.org/Case?id=A")
        self.assertEqual(canonical_url("javascript:alert(1)"), "")

    def test_rdf_feed_uses_namespaced_publication_date(self):
        payload = b'''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
            xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
          <item><title>Hospital reports data breach</title><link>https://example.org/a</link>
            <dc:date>2026-12-10T00:00:00Z</dc:date></item>
        </rdf:RDF>'''
        items = parse_feed(payload, "Test feed")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].date, DATE)
        self.assertEqual(items[0].date_kind, "published")


if __name__ == "__main__":
    unittest.main()
