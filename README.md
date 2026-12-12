# Cybersecurity News

Collect public reporting on cybersecurity incidents and attempts, group related
articles, and browse the results in a dashboard ranked by publisher coverage.

## Collect and view the news

Install [uv](https://docs.astral.sh/uv/) and run the following from the
repository checkout whose report you want to refresh. Use the primary checkout
if you want to keep its existing snapshot history. Collection needs internet
access. Viewing the generated dashboard works offline.

```sh
uv run --locked cyber_news.py
uv run --locked cyber_dashboard.py
```

1. The collector prints the candidate incident count and the path to the new
   `report.md`. Open its **Source intake** section to check which sources
   responded and which failed. Its sibling `incidents.json` contains the UTC
   collection window, per-source results, and article links. The collector can
   exit successfully when some sources fail if it still found incidents. If
   the collector fails before printing the report path, check the error before
   relying on the dashboard for current coverage.
2. Run the dashboard generator after every collection that writes a report.
   It prints the HTML path and how many snapshots it included. Open or reload
   `results/cyber-dashboard.html`. Check that the selected snapshot corresponds
   to this run and shows the same incident count as the collector's new
   `report.md`. The selector lists runs newest first and displays the
   collection time in your local time zone.
3. Use the snapshot selector to browse previous runs, filter by keyword or
   reported outcome, and expand an incident to see its source articles. You can
   also open a standalone `incidents.json` from the dashboard.

Seven days is the default. Pass `--days 1` for a daily window. If the collector
writes to a different directory, give the dashboard generator the same path.

```sh
uv run --locked cyber_news.py --days 1 --output-root /path/to/reports
uv run --locked cyber_dashboard.py --reports-dir /path/to/reports
```

That puts `cyber-dashboard.html` under the custom reports directory. Use
`--output` on the generator to put it elsewhere. The default `results/`
directory is ignored by Git. A custom directory inside the checkout can appear
in `git status`.

If the collector exits with status 1 after printing zero incidents, it still
writes the snapshot. Check **Source intake** before treating the empty result
as current coverage. Retry if the source failures look temporary, then rerun
the dashboard generator and repeat step 2 with the retry's `report.md`. The
empty snapshot remains in the selector alongside any retry and earlier runs.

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
