from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from web_router.exceptions import ProviderError

import httpx

import cyber_sources
from cyber_news import additional_jobs, fetch_parallel_news, record_job, window_contains, write_report
from cyber_news import article, canonical_url, collect, coverage, fetch_search_fallback, incident_status, parse_feed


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
            report(f"Oak Pharmacy reports data breach linked to widely exploited {cve}", "oak.example"),
            report(f"Elm University reports data breach linked to widely exploited {cve}", "elm.example"),
        ], {cve: {"date_added": "2026-12-08"}})
        self.assertEqual(len(incidents), 2)
        for incident in incidents:
            self.assertEqual(incident["coverage_score"], 1)
            self.assertEqual(incident["statuses"], ["reported_compromise"])
            self.assertIn(cve, incident["known_exploited"])

    def test_generic_headline_cannot_bridge_explicitly_different_victims(self):
        event = "data breach linked to widely exploited CVE-2026-12345"
        incidents = coverage([
            report(f"Report details {event}", "a.example"),
            report(f"Oak Pharmacy reports {event}", "b.example"),
            report(f"Elm University reports {event}", "c.example"),
        ], {})
        linked = [item["subjects"] for incident in incidents for item in incident["articles"]
                  if incident["coverage_score"] > 1]
        self.assertEqual([incident["coverage_score"] for incident in incidents], [2, 1])
        self.assertEqual(linked, [(), ("oak pharmacy",)])

    def test_shared_attacker_reporting_source_or_generic_subject_does_not_join_incidents(self):
        pairs = [
            ("Russian hackers hit Danish water utility", "Russian hackers hit Polish hospital"),
            ("FBI says Oak Pharmacy suffered data breach", "FBI says Elm University suffered data breach"),
            ("FBI says ransomware attack hit Oak Pharmacy", "FBI says ransomware attack hit Elm University"),
            ("FBI confirms ransomware attack hit Oak Pharmacy", "FBI confirms ransomware attack hit Elm University"),
            ("FBI probes ransomware attack on Oak Pharmacy", "FBI probes ransomware attack on Elm University"),
            ("FBI says it is investigating ransomware attack on Oak Pharmacy",
             "FBI says it is investigating ransomware attack on Elm University"),
            ("Microsoft says it blocked phishing attack on Oak Pharmacy",
             "Microsoft says it blocked phishing attack on Elm University"),
            ("FBI confirms data breach affecting Oak Pharmacy", "FBI confirms data breach affecting Elm University"),
            ("FBI confirms data breach affecting customers of Oak Pharmacy",
             "FBI confirms data breach affecting customers of Elm University"),
            ("FBI confirms ransomware attack after Oak Pharmacy outage",
             "FBI confirms ransomware attack after Elm University outage"),
            ("ICO confirms data breach linked to Oak Bank", "ICO confirms data breach linked to Elm Bank"),
            ("Hospital Confirms Data Breach in Colorado", "Hospital Confirms Data Breach in Maine"),
            ("Hospitals hit by ransomware in Ohio", "Hospitals hit by ransomware in Texas"),
            ("UK retailer hit by cyberattack, disrupting online orders",
             "UK retailer hit by cyberattack as stores report shortages"),
        ]
        for first, second in pairs:
            with self.subTest(first=first):
                incidents = coverage([report(first, "a.example"), report(second, "b.example")], {})
                self.assertEqual([item["coverage_score"] for item in incidents], [1, 1])

    def test_known_publisher_aliases_count_once_without_joining_unrelated_hosts(self):
        incidents = coverage([
            report("Oak Pharmacy reports ransomware attack", "cnn.com"),
            report("Oak Pharmacy confirms ransomware incident", "edition.cnn.com"),
            report("Oak Pharmacy discloses ransomware incident affecting customers", "news.shared.example"),
            report("Oak Pharmacy says it suffered ransomware attack after network outage", "local.shared.example"),
        ], {})
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["credited_publishers"],
                         ["cnn.com", "local.shared.example", "news.shared.example"])

    def test_claims_and_attempts_have_explicit_statuses(self):
        self.assertEqual(incident_status("Group claims ransomware attack on hospital", ""), "unverified")
        self.assertEqual(incident_status("Hospital blocked attempted ransomware attack", ""), "reported_attempt")
        self.assertEqual(incident_status("Hackers attempted to sell data stolen from hospital", ""),
                         "reported_compromise")
        self.assertEqual(incident_status("Vendor says bug is actively exploited", ""), "reported_exploitation")
        self.assertEqual(incident_status("Hospital reports ransomware attack", ""), "incident_reported")
        self.assertIsNone(incident_status("Vendor fixes critical vulnerability in update", ""))
        self.assertIsNone(incident_status("From Alpha to Beta: tracking cyberattacks and outages", ""))
        self.assertIsNone(incident_status("North Star cyberattack: Two hackings in two weeks", ""))

    def test_denial_or_uncertainty_takes_precedence(self):
        self.assertEqual(incident_status("Vendor says bug is not actively exploited", ""), "unverified")
        self.assertEqual(incident_status("Health system says no customer data was stolen", ""), "unverified")
        self.assertEqual(incident_status("Hospital confirms cyber incident", "It confirmed an outage and is "
                                        "investigating whether data was exposed."), "unverified")

    def test_uncertain_impact_does_not_make_a_reported_incident_unverified(self):
        self.assertEqual(incident_status("Acme reports ransomware attack", "Acme described the potential impact "
                                        "on customers."), "incident_reported")
        self.assertEqual(incident_status("Acme warns of potential impact from ransomware attack", ""),
                         "incident_reported")

    def test_explicit_self_report_still_names_the_victim(self):
        first = report("Acme says it suffered ransomware attack", "a.example")
        second = report("Acme confirms ransomware incident affecting services", "b.example")
        self.assertEqual(first.subjects, ("acme",))
        self.assertEqual([item["coverage_score"] for item in coverage([first, second], {})], [2])

    def test_same_victim_alone_does_not_merge_distinct_incidents(self):
        first = report("Acme reports ransomware attack", "a.example")
        second = report("Acme confirms data breach", "b.example")
        self.assertEqual(first.subjects, second.subjects)
        self.assertEqual([item["coverage_score"] for item in coverage([first, second], {})], [1, 1])

    @patch("cyber_news.additional_jobs", return_value=({}, {}))
    @patch("cyber_news.FEEDS", {})
    @patch("cyber_news.fetch_kev", return_value={})
    @patch("cyber_news.fetch_hn", return_value=[])
    @patch("cyber_news.fetch_search_fallback", return_value=[])
    @patch("cyber_news.time.sleep")
    @patch("cyber_news.WebRouter")
    def test_rate_limit_retries_then_invalid_response_uses_fallback(self, router_class, sleep, fallback, *_):
        router = router_class.return_value.__enter__.return_value
        rate_limit = ProviderError("gdelt", "HTTP 429 from GET /api/v2/doc/doc: Too Many Requests")
        router.call_vendor.side_effect = [rate_limit, Mock(data={"notice": "try again later"})]
        result = collect(DATE, 7)
        self.assertEqual(router.call_vendor.call_count, 2)
        sleep.assert_called_once()
        fallback.assert_called_once_with(7)
        self.assertEqual(result["routes"]["GDELT"]["status"], "error")
        self.assertEqual(result["routes"]["WebRouter · exa-mcp"]["status"], "ok")

    def test_blocked_attempt_does_not_inflate_coverage_of_confirmed_breach(self):
        incidents = coverage([
            report("North Valley Hospital reports phishing attempt", "wire.example"),
            report("North Valley Hospital confirms data breach", "regionalnews.example"),
        ], {})
        self.assertEqual([incident["coverage_score"] for incident in incidents], [1, 1])

    @patch("cyber_news.WebRouter")
    def test_fallback_uses_a_window_that_covers_the_requested_days(self, router_class):
        router = router_class.return_value.__enter__.return_value
        router.search.return_value = Mock(results=[])
        for days, recency in ((1, "day"), (7, "week"), (8, "month")):
            with self.subTest(days=days):
                self.assertEqual(fetch_search_fallback(days), [])
                self.assertEqual(router.search.call_args.kwargs["recency"], recency)

    @patch("cyber_news.WebRouter")
    def test_search_provider_roundup_is_not_credited_as_a_publisher(self, router_class):
        router = router_class.return_value.__enter__.return_value
        router.search.return_value = Mock(results=[
            Mock(title="North Valley Hospital confirms data breach and 9 more stories",
                 url="https://exa.ai/library/news/stories?ids=1", published_date=DATE, description=""),
            Mock(title="North Valley Hospital confirms data breach",
                 url="https://wire.example/news/hospital", published_date=DATE, description=""),
        ])
        self.assertEqual([item.publisher_id for item in fetch_search_fallback(7)], ["wire.example"])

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



class AdditionalSourceTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_optional_providers_are_disabled_without_credentials(self):
        jobs, disabled = additional_jobs(DATE, DATE)
        self.assertIn("Washington AG breach notices", jobs)
        self.assertIn("Bluesky · The Record", jobs)
        self.assertEqual(jobs["WebRouter · parallel-mcp"][0], "news")
        self.assertEqual(jobs["California AG breach notices"][0], "primary")
        self.assertEqual(jobs["RSS · Lemmy · Cybersecurity"][0], "lead")
        self.assertEqual(set(disabled), {"Brave News", "Tavily News", "X", "YouTube", "Reddit"})
        self.assertTrue(all(config["status"] == "disabled" for config in disabled.values()))

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": "key", "REDDIT_ACCESS_TOKEN": "token"}, clear=True)
    def test_brave_and_reddit_require_the_additional_configuration(self):
        jobs, disabled = additional_jobs(DATE, DATE)
        self.assertIn("BRAVE_NEWS_STORAGE_APPROVED=1", disabled["Brave News"]["reason"])
        self.assertIn("REDDIT_USER_AGENT", disabled["Reddit"]["reason"])
        self.assertFalse(any(route.startswith("Brave News") for route in jobs))
        self.assertNotIn("Reddit", jobs)

    @patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": "test-key", "BRAVE_NEWS_STORAGE_APPROVED": "1"}, clear=True)
    @patch("cyber_sources.request_json")
    def test_brave_regions_run_independent_queries(self, request):
        def response(*_, params, **_kwargs):
            if params["country"] == "MX":
                raise ValueError("Provider returned HTTP 429")
            return {"results": [{"title": "Hospital confirms data breach", "url": "https://example.com/breach",
                                 "page_age": "2026-12-10T00:00:00"}]}

        request.side_effect = response
        jobs, _ = additional_jobs(DATE, DATE)
        for region in ("English", "Mexico", "Brazil"):
            kind, fetch = jobs[f"Brave News · {region}"]
            self.assertEqual(kind, "news")
            if region == "Mexico":
                with self.assertRaisesRegex(ValueError, "HTTP 429"):
                    fetch()
            else:
                article, = fetch()
                self.assertEqual(article.date, DATE)
                self.assertEqual(article.date_kind, "search_dated")
        self.assertEqual([c.kwargs["params"]["search_lang"] for c in request.call_args_list],
                         ["en", "es", "pt-br"])

    @patch("cyber_sources.request_json")
    def test_optional_api_responses_produce_dated_records(self, request):
        date = DATE.isoformat()
        request.return_value = {"results": [{"title": "Hospital confirms data breach",
                                             "url": "https://news.test/story", "published_date": date}]}
        news, = cyber_sources.tavily_news("token", DATE, DATE)
        self.assertEqual(news.date, date)
        self.assertEqual(request.call_args.kwargs["json"]["topic"], "news")

        request.return_value = {"data": [{"id": "7", "text": "Hospital confirms data breach",
                                          "created_at": date, "entities": {
                                              "urls": [{"expanded_url": "https://news.test/story"}]}}]}
        tweet, = cyber_sources.x_recent_search("token")
        self.assertEqual(tweet.target_url, news.url)
        _, fetch_x = record_job("X", "lead", lambda: [tweet])
        self.assertEqual(fetch_x()[0].title, "X post")

        request.return_value = {"items": [{"id": {"videoId": "video"}, "snippet": {
            "title": "Hospital confirms data breach", "publishedAt": date}}]}
        video, = cyber_sources.youtube_search("token", DATE)
        self.assertEqual(video.url, "https://www.youtube.com/watch?v=video")
        self.assertNotIn("key", request.call_args.kwargs["params"])

        request.return_value = {"data": {"children": [{"data": {
            "title": "Hospital confirms data breach", "created_utc": DATE.timestamp(),
            "permalink": "/r/netsec/comments/a", "url_overridden_by_dest": news.url,
        }}]}}
        post, = cyber_sources.reddit_search("token", "test-app")
        self.assertEqual(post.date, date)
        self.assertEqual(post.target_url, news.url)
        self.assertEqual(request.call_args.kwargs["headers"]["User-Agent"], "test-app")
        _, fetch_reddit = record_job("Reddit", "lead", lambda: [post])
        self.assertEqual(fetch_reddit()[0].title, "Reddit post")

    @patch("cyber_news.FEEDS", {})
    @patch("cyber_news.fetch_kev", return_value={})
    @patch("cyber_news.fetch_hn", return_value=[])
    @patch("cyber_news.fetch_gdelt", return_value=[])
    @patch("cyber_news.additional_jobs")
    @patch("cyber_sources.request_json")
    def test_tavily_queries_both_boundary_days_and_filters_by_timestamp(self, request, extra, *_):
        now = DATE.replace(hour=12)
        cutoff = now - timedelta(days=7)
        request.return_value = {"results": [
            {"title": "Hospital reports ransomware attack", "url": f"https://example.com/{name}",
             "published_date": date.isoformat()}
            for name, date in (
                ("before", cutoff - timedelta(minutes=1)), ("start", cutoff),
                ("end", now), ("after", now + timedelta(minutes=1)),
            )
        ]}
        extra.return_value = ({
            "Tavily News": record_job("Tavily News", "news", lambda: cyber_sources.tavily_news("token", cutoff, now)),
        }, {})

        result = collect(now, 7)

        params = request.call_args.kwargs["json"]
        self.assertEqual((params["start_date"], params["end_date"]), ("2026-12-02", "2026-12-11"))
        self.assertTrue(params["filter_by_published_date"])
        urls = {item["url"] for incident in result["incidents"] for item in incident["articles"]}
        self.assertEqual(urls, {"https://example.com/start", "https://example.com/end"})

    @patch("cyber_sources.httpx.request")
    def test_provider_errors_leave_credentials_out_of_report_errors(self, request):
        response = httpx.Response(401, request=httpx.Request("GET", "https://example.com/?key=private"))
        request.return_value = response
        with self.assertRaisesRegex(ValueError, "^Provider returned HTTP 401$"):
            cyber_sources.request_json("https://example.com/?key=private")

    @patch("cyber_sources.request_json")
    def test_public_bluesky_record_keeps_post_and_link_and_skips_reposts(self, request):
        post = {
            "uri": "at://did:plc:test/app.bsky.feed.post/123",
            "author": {"did": "did:plc:test"},
            "record": {"createdAt": DATE.isoformat(), "text": "Read our reporting"},
            "embed": {"external": {"title": "Hospital confirms data breach", "uri": "https://news.test/story"}},
        }
        request.return_value = {"feed": [
            {"post": post, "reason": {"$type": "app.bsky.feed.defs#reasonRepost"}},
            {"post": post},
        ]}
        result, = cyber_sources.bluesky_author_feed("test")
        self.assertEqual(result.url, "https://bsky.app/profile/did:plc:test/post/123")
        self.assertEqual(result.target_url, "https://news.test/story")

    @patch("cyber_sources.request_json")
    def test_public_post_excerpts_are_shortened_after_classification(self, request):
        text = "Community update with additional background. " * 5 + "Hospital confirms a data breach."
        request.return_value = {"feed": [{"post": {
            "uri": "at://did:plc:test/app.bsky.feed.post/123", "author": {"did": "did:plc:test"},
            "record": {"createdAt": DATE.isoformat(), "text": text, "facets": [{"features": [
                {"$type": "app.bsky.richtext.facet#link", "uri": "https://news.test/article"},
            ]}]},
        }}]}
        _, fetch = record_job("Bluesky", "lead", lambda: cyber_sources.bluesky_author_feed("test"))
        bluesky, = fetch()
        payload = f'''<rss><channel><item><link>https://mastodon.test/post</link>
          <pubDate>Thu, 10 Dec 2026 00:00:00 GMT</pubDate><description><![CDATA[{text}
          <a class="mention" href="https://mastodon.test/person">Person</a>
          <a href="https://news.test/article">Read more</a>]]></description></item></channel></rss>'''
        mastodon, = parse_feed(payload.encode(), "Mastodon · Test", community=True)
        for item in (bluesky, mastodon):
            self.assertEqual(item.status, "reported_compromise")
            self.assertLessEqual(len(item.title), 160)
            self.assertNotIn("data breach", item.title)
            self.assertEqual(item.target_url, "https://news.test/article")

    @patch("cyber_news.FEEDS", {})
    @patch("cyber_news.fetch_kev", return_value={})
    @patch("cyber_news.fetch_hn", return_value=[])
    @patch("cyber_news.fetch_gdelt")
    @patch("cyber_news.additional_jobs")
    def test_community_and_primary_items_do_not_inflate_coverage(self, extra, gdelt, *_):
        news = report("Hospital confirms data breach", "news.test")
        gdelt.return_value = [news]
        post = cyber_sources.SourceRecord("Hospital confirms data breach", "https://social.test/post",
                                           DATE.isoformat(), target_url=news.url)
        standalone = cyber_sources.SourceRecord("Hospital confirms ransomware attack", "https://video.test/123",
                                                 DATE.isoformat())
        disclosure = cyber_sources.SourceRecord("Hospital data breach notice", "https://agency.test/notice",
                                                 "2026-12-03T00:00:00.000", date_kind="notice_date")
        discussion = cyber_sources.SourceRecord("Hospital confirms data breach", "https://social.test/advisory",
                                                 DATE.isoformat(), target_url=disclosure.url)
        first = cyber_sources.SourceRecord("Hospital confirms data breach", "https://social.test/first",
                                           DATE.isoformat(), target_url="https://paper.test/story")
        second = cyber_sources.SourceRecord("Hospital confirms data breach", "https://social.test/second",
                                            DATE.isoformat(), target_url=first.target_url)
        mastodon = b'''<rss><channel><item><link>https://social.test/rss</link><pubDate>Thu, 10 Dec 2026 00:00:00 GMT</pubDate>
          <description><![CDATA[Hospital confirms data breach
            <a rel="tag" href="https://social.test/tags/databreach">#databreach</a>
            <a href="https://other.test/explainer">Background</a>
            <a href="https://news.test/article?utm_source=rss">Report</a>]]></description></item></channel></rss>'''
        extra.return_value = ({
            "Bluesky": record_job("Bluesky", "lead", lambda: [post, discussion, first]),
            "Reddit": record_job("Reddit", "lead", lambda: [second]),
            "Mastodon": ("lead", lambda: parse_feed(mastodon, "Mastodon · Test", community=True)),
            "Video": record_job("Video", "lead", lambda: [standalone]),
            "Disclosure": record_job("Disclosure", "primary", lambda: [disclosure]),
        }, {})
        result = collect(DATE.replace(hour=12), 7)
        incident, = result["incidents"]
        self.assertEqual(incident["coverage_score"], 1)
        self.assertEqual(incident["articles"][0]["discovered_via"], ["Bluesky", "RSS · Mastodon · Test", "test"])
        grouped, video = result["unmatched_social_leads"]
        self.assertEqual(video["url"], standalone.url)
        self.assertEqual(grouped["target_url"], first.target_url)
        self.assertEqual(grouped["discovered_via"], ["Bluesky", "Reddit"])
        self.assertEqual(grouped["other_urls"], [second.url])
        filing, = result["primary_evidence"]
        self.assertEqual(filing["url"], disclosure.url)
        self.assertEqual(filing["discovered_via"], ["Bluesky", "Disclosure"])

    @patch("cyber_sources.request_json")
    def test_washington_query_keeps_unknown_causes_and_links_to_numbered_records(self, request):
        request.return_value = [
            {"id": "42", "name": "Test Hospital, ", "datesubmitted": "2026-12-10T00:00:00.000"},
            {"id": "invalid", "name": "Another Hospital", "datesubmitted": "2026-12-10T00:00:00.000"},
        ]
        filing, = cyber_sources.washington_breaches(DATE)
        self.assertEqual(filing.url, "https://data.wa.gov/resource/sb4j-ca4h.json?id=42")
        self.assertEqual(filing.title, "Test Hospital data breach notice")
        self.assertIn("databreachcause IS NULL", request.call_args.kwargs["params"]["$where"])

    @staticmethod
    def california_page(*reported_dates, has_next=True):
        rows = "".join(f"""
            <tr>
              <td class="views-field views-field-field-sb24-org-name">
                <a href="/ecrime/databreach/reports/sb24-{record_id}">Example &amp; Co.</a>
              </td>
              <td class="views-field-field-sb24-breach-date">07/01/2026</td>
              <td class="views-field views-field-created active">{reported}</td>
            </tr>
        """ for record_id, reported in enumerate(reported_dates, start=123))
        next_link = '<a title="Go to next page" href="?page=2">next</a>' if has_next else ""
        return Mock(text=f"<table>{rows}</table>{next_link}")

    @patch("cyber_sources.httpx.Client")
    def test_california_notice_links_and_reported_dates_follow_pagination(self, client_class):
        client = client_class.return_value.__enter__.return_value
        first_page = self.california_page("12/10/2026")
        first_page.text = first_page.text.replace('title="Go to next page"', 'rel="next"')
        client.get.side_effect = [
            first_page,
            self.california_page("12/09/2026"),
        ]
        records = list(cyber_sources.california_breaches(DATE))
        self.assertEqual([row.date for row in records], ["2026-12-10", "2026-12-09"])
        self.assertEqual(records[0].title, "Example & Co. data breach notice")
        self.assertEqual(records[0].url, "https://oag.ca.gov/ecrime/databreach/reports/sb24-123")
        self.assertEqual(records[0].date_kind, "notice_date")
        self.assertEqual([call.kwargs["params"]["page"] for call in client.get.call_args_list], [0, 1])

    @patch("cyber_news.FEEDS", {})
    @patch("cyber_news.fetch_kev", return_value={})
    @patch("cyber_news.fetch_hn", return_value=[])
    @patch("cyber_news.fetch_gdelt", return_value=[])
    @patch("cyber_news.additional_jobs")
    @patch("cyber_sources.httpx.Client")
    def test_california_keeps_valid_records_when_route_is_partial(self, client_class, extra, *_):
        client = client_class.return_value.__enter__.return_value
        route = "California AG breach notices"
        cutoff = DATE - timedelta(days=30)
        extra.return_value = ({
            route: record_job(route, "primary", lambda: cyber_sources.california_breaches(cutoff)),
        }, {})
        recent_page = self.california_page("12/10/2026")
        for pages, warning in (
            ([recent_page] * 8, "8-page limit"),
            ([recent_page, httpx.ReadTimeout("Timed out")], "stopped at page 2"),
            ([recent_page, Mock(text="<html>Unrecognized directory</html>")], "stopped at page 2"),
            ([self.california_page("12/10/2026", has_next=False)], "ended before the start"),
            ([self.california_page("12/10/2026", "unknown", has_next=False)], "1 malformed notice"),
        ):
            with self.subTest(warning=warning):
                client.get.reset_mock(side_effect=True)
                client.get.side_effect = pages
                result = collect(DATE, 30)
                self.assertEqual(result["routes"][route]["status"], "partial")
                self.assertIn(warning, result["routes"][route]["warning"])
                self.assertEqual(len(result["primary_evidence"]), 1)
                self.assertEqual(client.get.call_count, len(pages))

    @patch("cyber_sources.httpx.Client")
    def test_california_finishes_when_last_page_reaches_outside_window(self, client_class):
        client = client_class.return_value.__enter__.return_value
        client.get.side_effect = [self.california_page("12/09/2026", has_next=False)]
        filing, = cyber_sources.california_breaches(DATE)
        self.assertEqual(filing.date, "2026-12-09")
        client.get.assert_called_once()

    @patch("cyber_news.WebRouter")
    def test_parallel_preserves_date_precision_without_inventing_a_timestamp(self, router_class):
        router = router_class.return_value.__enter__.return_value
        router.search.return_value = Mock(results=[
            Mock(title="Hospital confirms data breach", url="https://example.com/date",
                 description="", published_date="2026-12-10"),
            Mock(title="Hospital confirms data breach", url="https://example.com/timed",
                 description="", published_date=DATE.isoformat()),
            Mock(title="Hospital confirms data breach", url="https://example.com/undated",
                 description="", published_date=None),
        ])
        day, timestamp = fetch_parallel_news(DATE)
        self.assertEqual(router.search.call_args.kwargs["provider"], "parallel-mcp")
        self.assertEqual((day.date_kind, timestamp.date_kind), ("search_date", "search_dated"))
        cutoff = DATE.replace(hour=12)
        self.assertTrue(window_contains(day, cutoff, cutoff))
        self.assertFalse(window_contains(timestamp, cutoff, cutoff))

    def test_report_keeps_multiline_source_errors_on_one_line(self):
        snapshot = {"window": {"start": DATE.isoformat(), "end": DATE.isoformat()}, "incidents": [],
                    "unmatched_social_leads": [], "routes": {
                        "Example": {"status": "error", "error": "Feed unavailable\nextra detail"},
                        "Optional": {"status": "disabled", "reason": "Missing key"},
                        "Directory": {"status": "partial", "qualifying_records": 4, "warning": "Page limit"},
                    }}
        with TemporaryDirectory() as folder:
            write_report(snapshot, Path(folder))
            description = (Path(folder) / "report.md").read_text()
        self.assertIn("- Example · Feed unavailable\n- Optional · Missing key\n", description)
        self.assertIn("- Directory · 4 records · Page limit\n", description)
        self.assertNotIn("extra detail", description)


if __name__ == "__main__":
    unittest.main()
