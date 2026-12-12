import json
from pathlib import Path
import re
import tempfile
import unittest

from cyber_dashboard import read_snapshots, render


def snapshot(incidents, *, end="2026-12-12T03:25:45+00:00"):
    return {
        "window": {"start": "2026-12-05T03:25:45+00:00", "end": end},
        "incidents": incidents,
    }


def incident(headline, score, articles=None):
    return {"headline": headline, "coverage_score": score, "articles": articles or []}


class DashboardTests(unittest.TestCase):
    def test_latest_report_is_readable_in_html_without_running_scripts(self):
        unsafe = '<img src=x onerror="alert(1)">'
        latest = snapshot([
            incident("Second incident", 1),
            incident(unsafe, 2, [
                {"title": "Original article", "url": "https://example.test/story?a=1&b=2"},
                {"title": "Unsafe link", "url": "javascript:alert(1)"},
            ]),
        ])
        earlier = snapshot([incident("Earlier incident", 1)], end="2026-12-11T03:25:45+00:00")
        page = render([latest, earlier])
        visible_html = page.split('<div id="interactive-report" hidden>', 1)[0]

        self.assertIn("Collection window · Dec 05, 2026", visible_html)
        self.assertIn('<dl class="metrics" id="metrics">', visible_html)
        self.assertIn('<dd id="event-count">2</dd>', visible_html)
        self.assertIn('<dd id="multi-source-count">1</dd>', visible_html)
        self.assertIn('<dd id="top-score">2</dd>', visible_html)
        self.assertEqual(re.findall(r'class="coverage-number">(\d+)<', visible_html), ["2", "1"])
        self.assertIn("https://example.test/story?a=1&amp;b=2", visible_html)
        self.assertIn("&lt;img src=x", visible_html)
        self.assertNotIn("<img src=x", page)
        self.assertNotIn('href="javascript:', visible_html)
        self.assertNotIn("Earlier incident", visible_html)
        self.assertIn("Earlier incident", page)

    def test_empty_dashboard_explains_that_there_are_no_saved_snapshots(self):
        dashboard = render([])
        self.assertIn("This dashboard has no saved collection snapshots.", dashboard)
        self.assertIn('<dl class="metrics" id="metrics" hidden>', dashboard)
        no_incidents = render([snapshot([])])
        self.assertIn("This snapshot has no incidents.", no_incidents)
        self.assertNotIn("This dashboard has no saved collection snapshots.", no_incidents)

    def test_empty_run_shows_failed_sources_and_retry_shows_new_data(self):
        failed = snapshot([], end="2026-12-11T03:25:45+00:00")
        failed["routes"] = {
            "Failed feed": {"status": "error", "error": "Connection error <retry>"},
            "Partial feed": {"status": "partial", "warning": "Reached the page limit"},
        }
        first_render = render([failed]).split('<div id="interactive-report" hidden>', 1)[0]
        self.assertIn("This snapshot has no incidents.", first_render)
        self.assertIn("Source intake <span>2 issues</span>", first_render)
        self.assertIn("Connection error &lt;retry&gt;", first_render)
        self.assertIn("Reached the page limit", first_render)

        retry = snapshot([incident("New incident", 1)])
        latest = render([retry, failed]).split('<div id="interactive-report" hidden>', 1)[0]
        self.assertIn("New incident", latest)
        self.assertNotIn("Connection error", latest)

    def test_normalizes_collection_window_and_accepts_integral_json_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "cyber-news-latest"
            directory.mkdir()
            report = snapshot([incident("Integral score", 2.0)], end="20261212T052545+0200")
            (directory / "incidents.json").write_text(json.dumps(report), encoding="utf-8")

            reports = read_snapshots(root)
            self.assertEqual(reports[0]["window"]["end"], "2026-12-12T03:25:45+00:00")
            self.assertIn('<span class="coverage-number">2</span>', render(reports))

    def test_invalid_newer_report_does_not_hide_older_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid = snapshot([incident("Earlier incident", 1)], end="2026-12-11T03:25:45+00:00")
            for folder, report in (
                ("cyber-news-old", valid),
                ("cyber-news-new", snapshot([incident("Invalid score", True)])),
            ):
                directory = root / folder
                directory.mkdir()
                (directory / "incidents.json").write_text(json.dumps(report), encoding="utf-8")

            self.assertEqual(read_snapshots(root), [valid])


if __name__ == "__main__":
    unittest.main()
