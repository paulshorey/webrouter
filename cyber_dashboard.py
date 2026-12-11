"""Render collected cyber incident snapshots as a standalone HTML dashboard."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "dashboard"
TOKEN = re.compile(r"__(DASHBOARD_CSS|DASHBOARD_JS|REPORT_DATA)__")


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
            if not isinstance(report["incidents"], list):
                raise ValueError("incidents must be an array")
            end = datetime.fromisoformat(report["window"]["end"])
            start = datetime.fromisoformat(report["window"]["start"])
            if start.tzinfo is None or end.tzinfo is None or start > end:
                raise ValueError("invalid collection window")
            snapshots.append((end, report))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Skipping {path}: {exc}", file=sys.stderr)
    return [report for _, report in sorted(snapshots, key=lambda snapshot: snapshot[0], reverse=True)]


def render(reports: list[dict]) -> str:
    report_data = json.dumps(reports, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    values = {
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
    with NamedTemporaryFile(mode="w", dir=output.parent, encoding="utf-8", delete=False) as staged:
        staged.write(page)
    Path(staged.name).replace(output)
    print(f"Wrote {output.resolve()} with {len(reports)} collection snapshots")


if __name__ == "__main__":
    main()
