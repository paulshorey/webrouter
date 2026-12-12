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

The collector reads direct reporting feeds from specialist, regional, and
local-language outlets, including BleepingComputer, DataBreaches.net, StateScoop,
MediaNama, ITWeb Africa, heise security, and Security NEXT. It also uses
[Nimble WebRouter](https://github.com/Nimbleway/webrouter) for GDELT, Hacker News,
and the CISA Known Exploited Vulnerabilities catalog. If GDELT fails, the
collector tries Exa. GDELT caps each run at 100 results, and individual feeds
may contain less than the requested window. The default routes need no account
or API key.

Open **Primary disclosures and advisories** for Washington state breach
notifications, government advisories, vendor research, and operator updates.
Open **Unmatched community leads** for stories surfaced by Hacker News, curated
Bluesky accounts, Mastodon, podcasts, and any enabled social or video search.
Those sections appear when the snapshot contains entries. When a community item
links to an article the collector already has, the article gains a discovery
route. Only items in the news reporting route contribute to the incident's
publisher coverage score.

Each run writes `report.md` and `incidents.json` to a new
`results/cyber-news-*/` directory. The snapshot records article links,
discovery routes, source failures, primary evidence, and unmatched leads.
The [source registry](cyber_sources.py) lists the additional feeds and accounts.

### Enable optional providers

Add the credentials for the providers you want to use to the ignored `.env` in
the primary checkout, then run the collector with that file. A provider without
credentials appears as disabled under **Source intake**.

```sh
uv run --locked --env-file .env cyber_news.py --days 7
uv run --locked cyber_dashboard.py
```

| Provider | What to set up | Environment variable |
| --- | --- | --- |
| [Brave News](https://api-dashboard.search.brave.com/documentation/services/news-search) | Create a Brave Search API account, choose a plan that includes News Search, and generate a subscription key. Check the [plan and billing terms](https://brave.com/search/api/) before enabling it. Each run makes three news searches for English, Spanish in Mexico, and Portuguese in Brazil. | `BRAVE_SEARCH_API_KEY` |
| [Tavily News](https://docs.tavily.com/api-reference/endpoint/search) | Create a [Tavily account and API key](https://app.tavily.com/). Each run uses one basic search credit. Check your included credits and add billing only if you want more capacity. | `TAVILY_API_KEY` |
| [X Recent Search](https://docs.x.com/x-api/posts/search/integrate/overview) | Create a developer app, obtain its app-only bearer token, and fund [pay-per-use API credits](https://docs.x.com/x-api/getting-started/pricing). Set a spending limit if desired. The collector makes one request for up to 25 posts. X recent search only covers the last seven days. | `X_BEARER_TOKEN` |
| [YouTube Data API](https://developers.google.com/youtube/v3/getting-started) | Enable YouTube Data API v3 in a Google Cloud project, then create and restrict an API key to that API. Review your [YouTube quota](https://developers.google.com/youtube/data/determine_quota_cost). Each run makes one search. | `YOUTUBE_API_KEY` |
| [Reddit Data API](https://support.reddithelp.com/hc/en-us/articles/42728983564564-Responsible-Builder-Policy) | Request explicit approval for this use case. After approval, provide a current read-only OAuth access token and the identifying user agent for your approved app. Renew the token when it expires. Each run makes one search across r/cybersecurity, r/netsec, and r/privacy. | `REDDIT_ACCESS_TOKEN` and `REDDIT_USER_AGENT` |

The optional news APIs can add publisher coverage. The social and video APIs
add leads. The collector applies the requested time window locally even when a
provider returns a broader window. Search-result dates may be page-age dates,
which can reflect an update. Washington notices use the filing date.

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
