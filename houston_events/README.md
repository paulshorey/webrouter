# Houston event and venue discovery

This collects a dated list of events and a directory of places that might host them. The default scope is Houston and a 30-mile radius around downtown for records with coordinates. The default event window is the next 30 calendar days in `America/Chicago`, including today. Results reflect the sources the run reached and the limits it applied.

## Run it

```sh
uv run --locked --group events python -m houston_events
```

Run with `--browser` to try local Chromium when a publisher page has no usable event data or has configured controls. WebRouter uses an installed Chrome or Chromium. If you have neither, install Chromium with `uv run --locked --group events playwright install chromium`.

Set `TICKETMASTER_API_KEY` in the environment to add Ticketmaster Discovery. Runs without that key collect the other sources. The two default web search adapters use public MCP endpoints subject to their rate limits. `--skip-search` keeps a run to the known calendar and venue sources.

```sh
uv run --locked --group events python -m houston_events \
  --days 14 --source 'Discovery Green' --source 'White Oak Music Hall' \
  --skip-search --skip-osm --browser
```

`--source` selects calendar entries. Municipal venue layers are independently configured and remain active. Use `--start YYYY-MM-DD` for a fixed window and `--help` for the page, search, and timeout limits. A new directory under `results/` is created for each run. An explicit `--output-dir` must be new.

## Sources and coverage

- **Publisher calendars** read event JSON-LD and follow a bounded number of same-site detail links. The White Oak adapter reads the stage and local show time from its calendar when the ticket link gives an explicit year. Dates remain date-only where the time is unknown. Streaming-only occurrences have no physical venue.
- **Public iCalendar feeds** expand repeating occurrences in the requested window. An empty or stale feed receives its own coverage status. The Houston Public Library feed is included alongside its public calendar so outages and data gaps are visible.
- **Municipal venue data** brings in Houston's library and community-center point layers. **OpenStreetMap** supplies additional potential hosts such as theaters, cinemas, galleries, stadiums, and live music venues. The workflow queries Overpass in small venue groups and reports any group that fails. Mapped websites remain leads until reviewed and added to the registry. OpenStreetMap-derived observations carry source links. See [OpenStreetMap attribution and ODbL](https://www.openstreetmap.org/copyright).
- **Ticketmaster Discovery** adds listings through the pinned WebRouter vendor catalog, with a geographic search and a dated window. Keep the publisher's schedule and the ticket link where both are known.
- **WebRouter Search** runs the discovery queries against each selected provider. Search results remain reviewable leads. A search result page can be added as a publisher source once its geography, ownership, and calendar format are checked.

## Read the output

| File | Contents |
| --- | --- |
| `events.json` | Each dated occurrence, with its local start, venue ID where available, source evidence, and any observed ticket link, schedule status, or free designation. Multiday events that overlap the window are included. |
| `venues.json` | Known and potential host locations, with evidence. `observed_host` means the run found an event linked to that venue. `potential_host` includes publisher seeds and geographic listings without a linked event in this run. |
| `leads.json` | Deduplicated provider results and calendars that need an adapter or manual follow-up. |
| `coverage.json` | Counts, limits, provider outcomes, request counts, failures, and each source's unique and exclusive contributions. Missing credentials and incomplete sources are visible. Costs are amounts returned by search providers when known. |

The run conservatively merges events that agree on normalized title, known start time, and venue. Venue matching uses the name and address, and fills a missing address or city only when there is one compatible known location. Fuzzy aliases and unconfirmed event times can still leave duplicates. Coordinates are used for radius filtering when present. Records from configured Houston calendars can remain in the output without coordinates, so treat their distance as unknown.

Copy [houston.json](houston.json) to extend the registry with `--config PATH`. Add a calendar using `name`, `url`, and an optional `detail_pattern` matching URL paths. For a feed, set `"type": "ical"`. A single-venue publisher can supply a `venue` object with `name`, `address`, `website`, and `category`, plus an `onsite_rooms` list when named rooms share that address. Use `virtual_locations` for publisher labels that mean streaming-only. For a known public calendar control, add a list of CSS selectors in `click` and enable `--browser`. Configure sources you trust to open in a local browser.

The output is a snapshot with coverage gaps. A source may hide full listings behind a login, publish only in an image, lack structured dates, return only the first page, or change its layout. Use the coverage report to decide which sources to add or improve before widening the search.

## Checks

```sh
uv run --locked --group events python -m unittest discover -s houston_events/tests
uv run --locked --group organizers python -m unittest discover -s organizers/tests
```
