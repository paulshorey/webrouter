"""Render collected cyber incident snapshots as a standalone HTML dashboard."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "dashboard"
TOKEN = re.compile(
    r"__(DASHBOARD_CSS|DASHBOARD_JS|REPORT_DATA|INITIAL_WINDOW|METRICS_HIDDEN|"
    r"EVENT_COUNT|MULTI_SOURCE_COUNT|TOP_SCORE|STATIC_REPORT)__"
)


def parse_finite_number(token: str) -> float:
    number = float(token)
    if not isfinite(number):
        raise ValueError(f"{token} is not a finite JSON number")
    return number


def read_snapshots(directory: Path) -> list[dict]:
    snapshots = []
    for path in sorted(directory.glob("cyber-news-*/incidents.json")):
        try:
            report = json.loads(
                path.read_text(encoding="utf-8"),
                parse_float=parse_finite_number,
                parse_constant=parse_finite_number,
            )
            incidents = report["incidents"]
            if not isinstance(incidents, list):
                raise ValueError("incidents must be an array")
            for row, incident in enumerate(incidents, start=1):
                if not valid_incident(incident):
                    raise ValueError(f"incident {row} must contain a headline and a valid coverage score")
            window = report["window"]
            start, end = (datetime.fromisoformat(window[key]) for key in ("start", "end"))
            if start.tzinfo is None or end.tzinfo is None:
                raise ValueError("invalid collection window")
            start, end = start.astimezone(UTC), end.astimezone(UTC)
            if start > end:
                raise ValueError("invalid collection window")
            window.update(start=start.isoformat(), end=end.isoformat())
            snapshots.append((end, report))
        except (OSError, OverflowError, ValueError, KeyError, TypeError) as exc:
            print(f"Skipping {path}: {exc}", file=sys.stderr)
    return [report for _, report in sorted(snapshots, key=lambda snapshot: snapshot[0], reverse=True)]


def valid_incident(item: object) -> bool:
    if not isinstance(item, dict) or not isinstance(item.get("headline"), str):
        return False
    score = item.get("coverage_score")
    return type(score) in (int, float) and 0 <= score <= 2**53 - 1 and score == int(score)


def evidence_link(item: dict) -> str:
    caption = escape(str(item.get("title") or item.get("publisher") or "Source"))
    url = item.get("url")
    if isinstance(url, str):
        try:
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname and not (parsed.username or parsed.password):
                return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{caption}</a>'
        except ValueError:
            pass
    return caption


def evidence_list(items: object) -> str:
    if not isinstance(items, list):
        return ""
    rows = "".join(f"<li>{evidence_link(item)}</li>" for item in items if isinstance(item, dict))
    return f'<ul class="evidence-list">{rows}</ul>' if rows else ""


def incident_order(incident: dict) -> tuple[int, timedelta, str]:
    try:
        date = datetime.fromisoformat(incident.get("latest_source_date"))
        date = date.replace(tzinfo=UTC) if date.tzinfo is None else date.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        date = datetime(1970, 1, 1, tzinfo=UTC)
    return -int(incident["coverage_score"]), datetime.max.replace(tzinfo=UTC) - date, incident["headline"].casefold()


def source_intake(report: dict) -> str:
    routes = report.get("routes")
    if not isinstance(routes, dict) or not routes:
        return ""
    rows = []
    issues = 0
    for name, result in routes.items():
        if not isinstance(result, dict):
            continue
        status = result.get("status")
        if status == "error":
            issues += 1
            detail = result.get("error") or "Intake failed"
        elif status == "partial":
            issues += 1
            detail = result.get("warning") or "Partial coverage"
        elif status == "disabled":
            detail = result.get("reason") or "Disabled"
        else:
            detail = "Completed"
        rows.append(f"<div><dt>{escape(name)}</dt><dd>{escape(str(detail))}</dd></div>")
    if not rows:
        return ""
    issue_label = f" <span>{issues} {'issue' if issues == 1 else 'issues'}</span>" if issues else ""
    return (
        '<details class="auxiliary"><summary>Source intake'
        f'{issue_label}</summary><dl class="route-list">{"".join(rows)}</dl></details>'
    )


def static_report(report: dict) -> str:
    rows = []
    for incident in sorted(report["incidents"], key=incident_order):
        headline = escape(incident["headline"])
        score = int(incident["coverage_score"])
        statuses = incident.get("statuses")
        outcomes = ", ".join(str(status).replace("_", " ").capitalize() for status in statuses) if isinstance(
            statuses, list
        ) else ""
        evidence = evidence_list(incident.get("articles")) or "<p>No article links in this snapshot.</p>"
        rows.append(
            '<details class="incident"><summary>'
            f'<span class="incident-title"><span class="chevron" aria-hidden="true"></span>'
            f'<strong>{headline}</strong></span><span class="outcomes">{escape(outcomes)}</span>'
            f'<span class="coverage-score"><span class="coverage-number">{score}</span></span>'
            f'</summary><div class="incident-evidence">{evidence}</div></details>'
        )
    count = len(rows)
    sections = [
        '<section class="ranking" aria-labelledby="static-ranking-heading">'
        '<div class="ranking-toolbar"><div class="ranking-heading">'
        '<h2 id="static-ranking-heading">Ranked incidents</h2>'
        '<p>Coverage score counts distinct credited publishers.</p></div></div>'
        '<div class="table-head">'
        f'<span>{count} {"incident" if count == 1 else "incidents"}</span>'
        '<span>Reported outcome</span><span>Coverage ↓</span></div>'
        + ("".join(rows) or '<p class="empty">This snapshot has no incidents.</p>')
        + '</section>'
    ]
    footnotes = [source_intake(report)]
    for key, title in (("primary_evidence", "Primary disclosures and advisories"),
                       ("unmatched_social_leads", "Unmatched community leads")):
        items = evidence_list(report.get(key))
        if items:
            footnotes.append(f'<details class="auxiliary"><summary>{title}</summary>{items}</details>')
    if any(footnotes):
        sections.append(f'<div class="footnotes">{"".join(footnotes)}</div>')
    return "".join(sections)


def initial_window(report: dict) -> str:
    window = report["window"]
    start, end = (datetime.fromisoformat(window[key]).astimezone(UTC) for key in ("start", "end"))
    return f"Collection window · {start:%b %d, %Y %H:%M} to {end:%b %d, %Y %H:%M} UTC"


def render(reports: list[dict]) -> str:
    report_data = json.dumps(reports, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    latest = reports[0] if reports else None
    scores = [int(row["coverage_score"]) for row in latest["incidents"]] if latest else []
    values = {
        "INITIAL_WINDOW": initial_window(latest) if latest else "No collection snapshot selected",
        "METRICS_HIDDEN": "" if latest else " hidden",
        "EVENT_COUNT": str(len(scores)),
        "MULTI_SOURCE_COUNT": str(sum(score >= 2 for score in scores)),
        "TOP_SCORE": str(max(scores, default=0)),
        "STATIC_REPORT": static_report(latest) if latest else (
            '<p class="empty">This dashboard has no saved collection snapshots.</p>'
        ),
        "DASHBOARD_CSS": (ASSETS / "dashboard.css").read_text(encoding="utf-8"),
        "DASHBOARD_JS": (ASSETS / "dashboard.js").read_text(encoding="utf-8"),
        "REPORT_DATA": report_data.replace("<", "\\u003c"),
    }
    template = (ASSETS / "index.html").read_text(encoding="utf-8")
    return TOKEN.sub(lambda match: values[match[1]], template)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "results")
    parser.add_argument("--output", type=Path, help="Defaults to cyber-dashboard.html in the reports directory")
    args = parser.parse_args()
    output = args.output or args.reports_dir / "cyber-dashboard.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    reports = read_snapshots(args.reports_dir)
    page = render(reports)
    with NamedTemporaryFile(mode="w", dir=output.parent, encoding="utf-8", errors="xmlcharrefreplace",
                            delete=False) as staged:
        staged.write(page)
    Path(staged.name).replace(output)
    print(f"Wrote {output.resolve()} with {len(reports)} collection snapshots")


if __name__ == "__main__":
    main()
