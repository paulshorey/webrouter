# Cybersecurity News

Collect public reporting on cybersecurity incidents and attempts, group related
articles, and browse the results in a dashboard ranked by publisher coverage.

## Collect and view the news

Install [uv](https://docs.astral.sh/uv/) and run from the repository root:

```sh
uv run --locked cyber_news.py
uv run --locked cyber_dashboard.py
```

Open `results/cyber-dashboard.html` in a browser. Use the snapshot selector to
browse previous runs, filter by keyword or reported outcome, and expand an
incident to see the articles that support it. You can also open a collector
snapshot from the dashboard. The generated page works offline.

The collector defaults to the past seven days. Use `--days 1` for a one-day
window or `--output-root DIRECTORY` to write snapshots elsewhere. When using a
custom output directory, pass the same directory to the dashboard generator as
`--reports-dir DIRECTORY`. Rerun the generator after collecting to update the
HTML.

## Sources and coverage

The collector reads six publisher and CERT feeds and uses
[Nimble WebRouter](https://github.com/Nimbleway/webrouter) for GDELT, Hacker News,
and the CISA Known Exploited Vulnerabilities catalog. It uses a keyless Exa
search if GDELT fails. The GDELT query requests up to 100 of the newest results
within the window, so a busy feed can leave older reporting out. Collection
requires no account or API key.

Each run writes `report.md` and `incidents.json` to a new
`results/cyber-news-*/` directory. The snapshot records article links,
discovery routes, source failures, and unmatched Hacker News leads.

Coverage scores count distinct credited publishers per incident. Publisher IDs
use the article hostname with `www.` removed and selected edition aliases
mapped to their main outlet. The collector excludes recognized multi-incident
roundups and collapses identical headlines as probable copies. Incidents with
the same score are ordered by the latest article date. An article can join a
group if it matches every article there and is within three days of each. A
shared victim name also needs corroboration from the incident type or headline
wording. Groupings and outcomes are inferred from headlines and summaries and
can be checked against the linked reporting. CISA catalog entries provide
context for referenced vulnerabilities.

Run the collector tests with `uv run --locked python -m unittest test_cyber_news`.

The original shopping demo is documented in the [WebRouter workshop guide](WORKSHOP.md).
