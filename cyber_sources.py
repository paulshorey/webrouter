"""HTTP adapters for additional public, news, and community sources."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit

import httpx


NEWS_FEEDS = {
    "BleepingComputer": "https://www.bleepingcomputer.com/feed/",
    "SecurityWeek": "https://www.securityweek.com/feed/",
    "The Register Security": "https://www.theregister.com/security/headlines.atom",
    "Computer Weekly IT Security": "https://www.computerweekly.com/rss/IT-security.xml",
    "DataBreaches.net": "https://databreaches.net/feed/",
    "The Hacker News": "https://feeds.feedburner.com/TheHackersNews",
    "Dark Reading": "https://www.darkreading.com/rss.xml",
    "CSO Online": "https://www.csoonline.com/feed/",
    "Help Net Security": "https://www.helpnetsecurity.com/feed/",
    "CyberScoop": "https://cyberscoop.com/feed/",
    "StateScoop": "https://statescoop.com/feed/",
    "Ars Technica Security": "https://arstechnica.com/security/feed/",
    "MediaNama": "https://www.medianama.com/feed/",
    "Rest of World": "https://restofworld.org/feed/latest/",
    "ITWeb Africa": "https://itweb.africa/rss",
    "WeLiveSecurity (Spanish)": "https://www.welivesecurity.com/es/rss/feed/",
    "heise security (German)": "https://www.heise.de/security/rss/news-atom.xml",
    "Security NEXT (Japanese)": "https://www.security-next.com/feed",
    "ScanNetSecurity (Japanese)": "https://scan.netsecurity.ne.jp/rss/index.rdf",
    "Golem Security (German)": "https://rss.golem.de/rss.php?feed=RSS2.0&ms=security",
    "Security.NL (Dutch)": "https://www.security.nl/rss/headlines.xml",
    "404 Media": "https://www.404media.co/rss/",
    "TechCrunch Security": "https://techcrunch.com/category/security/feed/",
    "BBC Technology": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "The Guardian Cybercrime": "https://www.theguardian.com/technology/cybercrime/rss",
}
PRIMARY_FEEDS = {
    "CISA cybersecurity advisories": "https://www.cisa.gov/cybersecurity-advisories/all.xml",
    "Microsoft Security": "https://www.microsoft.com/en-us/security/blog/feed/",
    "AWS Security": "https://aws.amazon.com/blogs/security/feed/",
    "Google Threat Intelligence": "https://feeds.feedburner.com/threatintelligence/pvexyqv7v0v",
    "Cloudflare Status": "https://www.cloudflarestatus.com/history.rss",
    "GitHub Status": "https://www.githubstatus.com/history.rss",
    "Cisco Talos": "https://blog.talosintelligence.com/rss/",
    "Sophos X-Ops": "https://www.sophos.com/en-us/category/threat-research/feed",
    "United Kingdom NCSC": "https://www.ncsc.gov.uk/api/1/services/v1/news-rss-feed.xml",
    "Australia ACSC": "https://www.cyber.gov.au/rss/alerts",
    "Netherlands NCSC": "https://advisories.ncsc.nl/rss/advisories",
    "Spain INCIBE": "https://www.incibe.es/incibe-cert/alerta-temprana/avisos/feed",
}
LEAD_FEEDS = {
    "Mastodon · Brian Krebs": "https://infosec.exchange/@briankrebs.rss",
    "Mastodon · #databreach": "https://infosec.exchange/tags/databreach.rss",
    "Mastodon · #ransomware": "https://infosec.exchange/tags/ransomware.rss",
    "Risky Business podcast": "https://risky.biz/feeds/risky-business/",
    "Risky Business News": "https://risky.biz/feeds/risky-business-news/",
    "SANS Internet Storm Center": "https://isc.sans.edu/rssfeed.xml",
    "Lobsters Security": "https://lobste.rs/t/security.rss",
    "Lemmy · Cybersecurity": "https://lemmy.world/feeds/c/cybersecurity.xml",
    "CISO News filing index": "https://www.cisonews.net/rss.xml",
}
BLUESKY_ACCOUNTS = {
    "BleepingComputer": "bleepingcomputer.com",
    "The Record": "therecordmedia.bsky.social",
    "Brian Krebs": "briankrebs.bsky.social",
}
BRAVE_QUERIES = {
    "English": ('ransomware OR "data breach" OR cyberattack', "ALL", "en"),
    "Mexico": ('ciberataque OR "filtración de datos" OR ransomware', "MX", "es"),
    "Brazil": ('ciberataque OR "vazamento de dados" OR ransomware', "BR", "pt-br"),
}


@dataclass(frozen=True)
class SourceRecord:
    title: str
    url: str
    date: str
    summary: str = ""
    target_url: str = ""
    date_kind: str = "published"
    display_title: str = ""
    linked_urls: tuple[str, ...] = ()


def request_json(url: str, *, method: str = "GET", **kwargs):
    try:
        response = httpx.request(method, url, timeout=20, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        # Provider URLs may include credentials or tokens. Keep them out of snapshots.
        raise ValueError(f"Provider returned HTTP {exc.response.status_code}") from None
    except httpx.RequestError as exc:
        raise ValueError(f"Provider request failed ({type(exc).__name__})") from None
    except ValueError:
        raise ValueError("Provider returned invalid JSON") from None


def news_records(rows: list[dict], *, date_kind: str) -> Iterator[SourceRecord]:
    for row in rows:
        date = row.get("page_age") or row.get("published_date") or ""
        yield SourceRecord(row.get("title") or "", row.get("url") or "", date,
                           row.get("description") or row.get("content") or "", date_kind=date_kind)


def brave_news(key: str, cutoff: datetime, now: datetime, query: str, country: str,
               language: str) -> Iterator[SourceRecord]:
    payload = request_json(
        "https://api.search.brave.com/res/v1/news/search", headers={"X-Subscription-Token": key},
        params={"q": query, "country": country, "search_lang": language, "count": 20,
                "freshness": f"{cutoff.date()}to{now.date()}"},
    )
    yield from news_records(payload["results"], date_kind="search_dated")


def tavily_news(key: str, cutoff: datetime, now: datetime) -> Iterator[SourceRecord]:
    # Tavily describes its calendar filters as exclusive. Collection checks exact timestamps.
    first_day = cutoff.date() - timedelta(days=1)
    last_day = now.date() + timedelta(days=1)
    payload = request_json(
        "https://api.tavily.com/search", method="POST", headers={"Authorization": f"Bearer {key}"},
        json={"query": "ransomware incidents, data breaches and cyberattacks in public reporting worldwide",
              "topic": "news", "search_depth": "basic", "max_results": 20,
              "start_date": first_day.isoformat(), "end_date": last_day.isoformat(),
              "filter_by_published_date": True},
    )
    yield from news_records(payload["results"], date_kind="search_dated")


def bluesky_author_feed(handle: str) -> Iterator[SourceRecord]:
    payload = request_json(
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed",
        params={"actor": handle, "filter": "posts_no_replies", "limit": 50},
    )
    for entry in payload["feed"]:
        if entry.get("reason", {}).get("$type") == "app.bsky.feed.defs#reasonRepost":
            continue
        post = entry["post"]
        record = post["record"]
        link = post.get("embed", {}).get("external", {})
        text = record.get("text") or ""
        linked_title = link.get("title") or ""
        linked_urls = tuple(feature["uri"] for facet in record.get("facets", []) for feature in facet["features"]
                            if feature.get("$type") == "app.bsky.richtext.facet#link" and feature.get("uri"))
        url = f"https://bsky.app/profile/{post['author']['did']}/post/{post['uri'].rsplit('/', 1)[-1]}"
        yield SourceRecord(linked_title or text, url, record.get("createdAt") or "", text,
                           link.get("uri") or "", "submitted", display_title="" if linked_title else text,
                           linked_urls=linked_urls)


def x_recent_search(token: str) -> Iterator[SourceRecord]:
    payload = request_json(
        "https://api.x.com/2/tweets/search/recent", headers={"Authorization": f"Bearer {token}"},
        params={"query": '(ransomware OR "data breach" OR cyberattack) -is:retweet has:links',
                "max_results": 25, "tweet.fields": "created_at,entities"},
    )
    if "data" not in payload and not isinstance(payload.get("meta", {}).get("result_count"), int):
        raise ValueError("X returned no search results or result count")
    for post in payload.get("data", []):
        links = post.get("entities", {}).get("urls", [])
        link = next((item for item in links if item.get("expanded_url")), {})
        yield SourceRecord(post["text"], f"https://x.com/i/web/status/{post['id']}",
                           post["created_at"], target_url=link.get("expanded_url") or "", date_kind="submitted",
                           display_title=link.get("title") or "X post")


def youtube_search(key: str, cutoff: datetime) -> Iterator[SourceRecord]:
    payload = request_json(
        "https://www.googleapis.com/youtube/v3/search", headers={"X-Goog-Api-Key": key},
        params={"part": "snippet", "type": "video", "order": "date", "maxResults": 25,
                "q": "ransomware|data breach|cyberattack", "publishedAfter": cutoff.isoformat()},
    )
    for item in payload["items"]:
        snippet = item["snippet"]
        yield SourceRecord(snippet["title"], f"https://www.youtube.com/watch?v={item['id']['videoId']}",
                           snippet["publishedAt"], snippet.get("description") or "")


def reddit_search(token: str, user_agent: str) -> Iterator[SourceRecord]:
    payload = request_json(
        "https://oauth.reddit.com/r/cybersecurity+netsec+privacy/search",
        headers={"Authorization": f"Bearer {token}", "User-Agent": user_agent},
        params={"q": 'ransomware OR "data breach" OR cyberattack', "restrict_sr": "on",
                "sort": "new", "t": "month", "limit": 50, "type": "link"},
    )
    for item in payload["data"]["children"]:
        post = item["data"]
        date = datetime.fromtimestamp(post["created_utc"], tz=UTC)
        yield SourceRecord(post["title"], f"https://www.reddit.com{post['permalink']}", date.isoformat(),
                           post.get("selftext") or "", post.get("url_overridden_by_dest") or "", "submitted",
                           display_title="Reddit post")


def washington_breaches(cutoff: datetime) -> Iterator[SourceRecord]:
    url = "https://data.wa.gov/resource/sb4j-ca4h.json"
    rows = request_json(
        url,
        params={"$where": f"datesubmitted >= '{cutoff.date()}T00:00:00' AND "
                          "(databreachcause IS NULL OR databreachcause != 'Theft or Mistake')",
                "$order": "datesubmitted DESC, id DESC",
                "$limit": 500, "$select": "id,name,datesubmitted,databreachcause,cyberattacktype"},
    )
    if not isinstance(rows, list):
        raise ValueError("Washington breach response was not an array")
    for row in rows:
        name = (row.get("name") or "").strip(" ,")
        record_id = str(row.get("id", ""))
        if name and record_id.isascii() and record_id.isdigit():
            details = " · ".join(value for value in (row.get("databreachcause"), row.get("cyberattacktype")) if value)
            params = urlencode({"id": record_id})
            yield SourceRecord(f"{name} data breach notice", f"{url}?{params}", row["datesubmitted"],
                               details, date_kind="notice_date")


CALIFORNIA_BREACHES_URL = "https://oag.ca.gov/privacy/databreach/list"
CALIFORNIA_REPORT_LIMIT = 8


class IncompleteSource(ValueError):
    """A source returned records but could not cover the full requested window."""


class CaliforniaBreachTable(HTMLParser):
    """Read organization links and report dates from the public breach directory."""

    def __init__(self, boundary: str):
        super().__init__()
        self.records: list[SourceRecord] = []
        self.has_next = False
        self.skipped_rows = 0
        self._boundary = boundary
        self._cell = ""
        self._url = ""
        self._name: list[str] = []
        self._reported: list[str] = []
        self._organization_row = False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._organization_row = False
            self._url = ""
            self._name.clear()
            self._reported.clear()
        if tag == "td":
            classes = dict(attrs).get("class", "").split()
            if "views-field-field-sb24-org-name" in classes:
                self._cell = "organization"
                self._organization_row = True
            elif "views-field-created" in classes:
                self._cell = "reported"
        if tag != "a":
            return
        link = dict(attrs)
        if link.get("title") == "Go to next page" or "next" in (link.get("rel") or "").split():
            self.has_next = True
        if self._cell == "organization":
            try:
                url = urljoin(CALIFORNIA_BREACHES_URL, link.get("href") or "")
                parsed = urlsplit(url)
            except ValueError:
                return
            if parsed.scheme == "https" and parsed.netloc == "oag.ca.gov" and parsed.path.startswith(
                "/ecrime/databreach/reports/"
            ):
                self._url = url

    def handle_data(self, data):
        if self._cell == "organization":
            self._name.append(data)
        elif self._cell == "reported":
            self._reported.append(data)

    def handle_endtag(self, tag):
        if tag == "td":
            self._cell = ""
        if tag != "tr" or not self._organization_row:
            return
        name = " ".join("".join(self._name).split())
        try:
            day = datetime.strptime("".join(self._reported).strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            self.skipped_rows += 1
            return
        if self._url and name:
            self.records.append(SourceRecord(f"{name} data breach notice", self._url,
                                             day, date_kind="notice_date"))
        elif day >= self._boundary:
            self.skipped_rows += 1

    def finish(self) -> None:
        if not self.records:
            raise ValueError("California breach directory did not contain recognizable notice rows")


def california_breaches(cutoff: datetime) -> Iterator[SourceRecord]:
    warnings = []
    skipped_rows = 0
    boundary = cutoff.date().isoformat()
    with httpx.Client(timeout=15) as client:
        for page in range(CALIFORNIA_REPORT_LIMIT):
            table = CaliforniaBreachTable(boundary)
            try:
                response = client.get(CALIFORNIA_BREACHES_URL,
                                      params={"order": "created", "sort": "desc", "page": page})
                response.raise_for_status()
                table.feed(response.text)
                table.close()
                table.finish()
            except (httpx.HTTPError, ValueError) as exc:
                if page == 0:
                    raise
                reason = str(exc).split("\n", 1)[0][:220] or type(exc).__name__
                warnings.append(f"California breach directory stopped at page {page + 1}. {reason}")
                break
            skipped_rows += table.skipped_rows
            yield from table.records
            if min(item.date for item in table.records) < boundary:
                break
            if not table.has_next:
                warnings.append("California breach directory ended before the start of the requested window.")
                break
        else:
            warnings.append(f"California breach directory reached the {CALIFORNIA_REPORT_LIMIT}-page limit "
                            "before covering the requested window.")
    if skipped_rows:
        warnings.append(f"California breach directory skipped {skipped_rows} malformed notice rows.")
    if warnings:
        raise IncompleteSource(" ".join(warnings))
