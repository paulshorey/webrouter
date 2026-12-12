"""HTTP adapters for additional public, news, and community sources."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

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
}
PRIMARY_FEEDS = {
    "CISA cybersecurity advisories": "https://www.cisa.gov/cybersecurity-advisories/all.xml",
    "Microsoft Security": "https://www.microsoft.com/en-us/security/blog/feed/",
    "AWS Security": "https://aws.amazon.com/blogs/security/feed/",
    "Google Threat Intelligence": "https://feeds.feedburner.com/threatintelligence/pvexyqv7v0v",
    "Cloudflare Status": "https://www.cloudflarestatus.com/history.rss",
}
LEAD_FEEDS = {
    "Mastodon · Brian Krebs": "https://infosec.exchange/@briankrebs.rss",
    "Mastodon · #databreach": "https://infosec.exchange/tags/databreach.rss",
    "Mastodon · #ransomware": "https://infosec.exchange/tags/ransomware.rss",
    "Risky Business podcast": "https://risky.biz/feeds/risky-business/",
    "Risky Business News": "https://risky.biz/feeds/risky-business-news/",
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
