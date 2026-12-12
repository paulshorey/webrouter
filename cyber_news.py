"""Collect and score public cyber incident reporting through keyless sources."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
from textwrap import shorten
import time
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx
from web_router import WebRouter
from web_router.exceptions import ProviderError

import cyber_sources


FEEDS = {
    "The Record": "https://therecord.media/feed",
    "KrebsOnSecurity": "https://krebsonsecurity.com/feed/",
    "Infosecurity Magazine": "https://www.infosecurity-magazine.com/rss/news/",
    "CERT-FR": "https://cert.cyber.gouv.fr/feed/",
    "CERT-EU": "https://cert.europa.eu/publications/security-advisories-rss",
    "JPCERT/CC": "https://www.jpcert.or.jp/rss/jpcert.rdf",
    **cyber_sources.NEWS_FEEDS,
}
GDELT_QUERY = ('(ransomware OR "data breach" OR cyberattack OR "cyber attack" OR '
               '"exploited in the wild" OR "attempted intrusion" OR "blocked attack")')
KEV_URL = "https://www.cisa.gov/known-exploited-vulnerabilities-catalog"
PUBLISHER_ALIASES = {
    "edition.cnn.com": "cnn.com",
    "uk.news.yahoo.com": "news.yahoo.com",
}

CVE = re.compile(r"\bCVE-\d{4}-\d{4,}\b", re.IGNORECASE)
ATTEMPT = re.compile(
    r"\b(?:attack|exploit|intrusion|phishing) attempts?\b|"
    r"\battempt(?:ed|s)? to (?:breach|hack|exploit|compromise|deploy ransomware|"
    r"gain (?:unauthori[sz]ed )?access|steal (?:data|credentials))\b|"
    r"\b(?:attempted|blocked|foiled|thwarted)\b[^.]{0,50}\b(?:attack|intrusion|breach|phishing)\b|"
    r"tentative[s]? d['’](?:intrusion|exploitation)|tentativas? de (?:ataque|invas[aã]o)|"
    r"intentos? de (?:ataque|intrusi[oó]n)|攻撃の試み|攻撃を阻止", re.IGNORECASE,
)
EXPLOITATION = re.compile(
    r"\b(?:actively exploited|active exploitation|exploited in the wild|exploitation in the wild)\b|"
    r"\b(?:attackers|hackers|threat actors) (?:have )?exploit(?:s|ed|ing)?\b|"
    r"exploitation active|activement exploit[ée]|explora(?:ç[aã]o|da) ativa|"
    r"explotaci[oó]n activa|悪用を確認|悪用されている", re.IGNORECASE,
)
COMPROMISE = re.compile(
    r"\b(?:data (?:breach|theft|leak)|security breach|unauthori[sz]ed access|"
    r"stolen (?:data|records)|data (?:was |were )?(?:stolen|exposed|leaked)|"
    r"hit by ransomware|compromised accounts?)\b|"
    r"fuite de donn[ée]es|vol de donn[ée]es|vazamento de dados|filtraci[oó]n de datos|"
    r"fuga de dados|daten (?:gestohlen|abgeflossen)|datenleck|datendiebstahl|"
    r"情報漏[え洩]い?|不正アクセス", re.IGNORECASE,
)
POSSIBLE_INCIDENT = re.compile(
    r"\b(?:cyber[- ]?attacks?|cyber(?:security)? incidents?|ransomware|"
    r"phishing campaign|hackers? (?:breach|hit|claim)|hacked|DDoS)\b|"
    r"cyberattaque|rançongiciel|ciberataque|ataque cibern[eé]tico|cyberangriff|hackerangriff|サイバー攻撃|ランサムウェア", re.IGNORECASE,
)
HEDGED = re.compile(
    r"\b(?:claim(?:s|ed)?|alleg(?:edly|ed)|suspect(?:ed|s)?|possible|potential|whether|"
    r"denies|denied|no evidence|no signs?|no indication|fake (?:breach|claim)|hoax)\b|"
    r"\b(?:no (?:known |confirmed )?(?:data breach|unauthori[sz]ed access|active exploitation)|"
    r"no (?:\w+ )?data (?:was |were )?(?:stolen|exposed|leaked)|"
    r"not (?:known to be |currently |actively )*(?:exploited|compromised|stolen|exposed|leaked))\b|"
    r"présum[ée]|soupçonn[ée]|"
    r"supuesta|suposto|と主張|可能性", re.IGNORECASE,
)
IMPACT_HEDGE = re.compile(r"\b(?:possible|potential) (?:impacts?|effects?|consequences?)\b", re.IGNORECASE)
STOP_WORDS = set((
    "a an and are as at be by for from has have in is it its of on or s that the to was were will with "
    "after amid during into over via und les des une avec pour dans sur los las del de dos das em"
).split())
GENERIC_WORDS = set((
    "attack attacked attacks breach breaches breached confirmed confirms compromise compromised cyber "
    "cyberattack cyberattacks cybersecurity data disclosed discloses exploit exploitation hackers hacked "
    "incident incidents leak leaked millions new phishing ransomware report reports security stolen hit by "
    "block blocked blocking blocks investigating investigate investigates investigated probe probes probed "
    "probing say says said targeting affecting customers employees involving linked"
).split())
SUBJECT = re.compile(
    r"^(?P<name>[\w&’'. -]{2,65}?)\s+(?:(?P<statement>(?i:says|confirms?|reports?|discloses?|disclosed|"
    r"reveals?))|(?i:suffer(?:s|ed)?|(?:(?:was|were)\s+)?hit\s+by|website\s+offline))\b"
)
ACTORS = {"attackers", "criminals", "gang", "hackers", "officials", "police", "researchers"}
GENERIC_SUBJECTS = {
    "agency", "american", "british", "business", "company", "eu", "european", "firm", "global",
    "government", "hospital", "insurer", "local", "national", "organization", "regional", "retailer",
    "school", "uk", "university", "us", "utilities", "utility", "vendor", "water",
}
SELF_REPORT = re.compile(
    r"^\s+(?:that\s+)?it\s+(?:suffer(?:s|ed)?|experienced|"
    r"(?:was|has been|had been)\s+(?:breached|compromised|hacked|hit by))\b", re.IGNORECASE,
)
DIRECT_INCIDENT = re.compile(
    r"^\s+(?:(?:an?|the)\s+)?(?:cyber[- ]?attack|cyber(?:security)? incident|data (?:breach|leak|theft)|"
    r"ddos attack|intrusion|phishing (?:attack|attempt)|ransomware (?:attack|incident)|security breach|"
    r"unauthori[sz]ed access)\b", re.IGNORECASE,
)
OWN_IMPACT = re.compile(
    r"^(?:affecting|disrupts?|involving)\s+(?:its\s+)?(?:appointments?|clients?|consumers?|customers?|"
    r"employees?|operations?|patients?|records?|services?|systems?|users?)\b", re.IGNORECASE,
)
EXTERNAL_TARGET = re.compile(r"^\s+(?:at|for|of|on)\b", re.IGNORECASE)
INCIDENT_CONTEXT = re.compile(r"^(?:after|linked to)\s+", re.IGNORECASE)
ATTRIBUTION = re.compile(r"^\s+(?:that\s+)?", re.IGNORECASE)
ATTACK_TYPES = re.compile(r"\b(?:ransomware|phishing|ddos)\b", re.IGNORECASE)
DATA_INCIDENT = re.compile(
    r"\b(?:data (?:breach|leak|theft)|unauthori[sz]ed access|"
    r"(?:consumer|customer|employee|medical|patient) (?:data|information|records))\b", re.IGNORECASE,
)
ROUNDUP = re.compile(
    r"\b(?:attacks?|incidents?|payments?)\s+(?:up|down|rise|fall|surge)\s+\d|"
    r"\b(?:tracking (?:cyberattacks|cyber attacks|breaches)|breaches digest|"
    r"(?:news|attacks) (?:today|from the past week)|security briefings)\b|"
    r"\b(?:two|three|four|five|[2-9]|[1-9]\d+) (?:hackings|cyberattacks|cyber attacks|breaches) "
    r"in (?:\w+ )?(?:days|weeks|months)\b", re.IGNORECASE,
)


@dataclass(frozen=True)
class Article:
    title: str
    url: str
    publisher: str
    publisher_id: str
    date: datetime
    date_kind: str
    route: str
    status: str
    cves: tuple[str, ...] = ()
    subjects: tuple[str, ...] = ()
    source_country: str | None = None
    language: str | None = None
    target_url: str = ""
    linked_urls: tuple[str, ...] = ()


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    for parser in (datetime.fromisoformat, parsedate_to_datetime, gdelt_date):
        try:
            parsed = parser(value)
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)
        except (ValueError, TypeError, OverflowError):
            continue
    return None


def gdelt_date(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def canonical_url(value: str) -> str:
    try:
        url = urlsplit(value.strip())
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
            return ""
    except ValueError:
        return ""
    query = sorted((name, val) for name, val in parse_qsl(url.query, keep_blank_values=True)
                   if not name.lower().startswith("utm_") and name.lower() not in {"fbclid", "gclid"})
    return urlunsplit((url.scheme, url.netloc.lower(), url.path or "/", urlencode(query), ""))


def publisher_id(url: str) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return PUBLISHER_ALIASES.get(host, host)


FEED_PUBLISHERS = {publisher_id(url): label for label, url in FEEDS.items()}


def clean_text(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value)).split())


def incident_status(title: str, summary: str) -> str | None:
    if ROUNDUP.search(title):
        return None
    initial_clause = re.split(r"\s+(?:after|as|amid)\s+", title, maxsplit=1, flags=re.IGNORECASE)[0]
    if HEDGED.search(IMPACT_HEDGE.sub("", initial_clause)):
        return "unverified" if any(pattern.search(title) for pattern in
                                   (ATTEMPT, EXPLOITATION, COMPROMISE, POSSIBLE_INCIDENT)) else None
    if ATTEMPT.search(title):
        return "reported_attempt"
    if COMPROMISE.search(title):
        return "reported_compromise"
    if EXPLOITATION.search(title):
        return "reported_exploitation"
    if not POSSIBLE_INCIDENT.search(title) and not EXPLOITATION.search(summary):
        return None
    if HEDGED.search(IMPACT_HEDGE.sub("", summary)):
        return "unverified"
    if COMPROMISE.search(summary) and re.search(r"\bconfirm(?:s|ed)\b", summary, re.IGNORECASE):
        return "reported_compromise"
    if EXPLOITATION.search(summary):
        return "reported_exploitation"
    return "incident_reported"


def declares_own_incident(verb: str, remainder: str) -> bool:
    if SELF_REPORT.match(remainder):
        return True
    incident = DIRECT_INCIDENT.match(remainder)
    if verb.casefold() == "says" or not incident:
        return False
    qualifier = remainder[incident.end():].strip()
    if qualifier in {"", ".", "!"}:
        return True
    impact = OWN_IMPACT.match(qualifier)
    if impact:
        return not EXTERNAL_TARGET.match(qualifier[impact.end():])
    context = INCIDENT_CONTEXT.match(qualifier)
    if not context:
        return False
    detail = qualifier[context.end():]
    return not detail[:1].isupper() or bool(CVE.match(detail))


def named_subjects(title: str) -> tuple[str, ...]:
    match = SUBJECT.match(title)
    if not match:
        return ()
    if match["statement"] and not declares_own_incident(match["statement"], title[match.end():]):
        attributed = ATTRIBUTION.sub("", title[match.end():], count=1)
        match = SUBJECT.match(attributed)
        if not match or (match["statement"] and not declares_own_incident(match["statement"], attributed[match.end():])):
            return ()
    name = match["name"]
    if not name[0].isupper() or name.casefold().startswith(("the ", "a ", "an ", "major ")):
        return ()
    words = [word for word in title_words(name) if word not in {"group", "inc", "ltd", "corp"}]
    if ACTORS.intersection(words) or all(
        word in GENERIC_WORDS or word in GENERIC_SUBJECTS or word.removesuffix("s") in GENERIC_SUBJECTS
        for word in words
    ):
        return ()
    latin = unicodedata.normalize("NFKD", " ".join(words))
    return ("".join(char for char in latin if not unicodedata.combining(char)),)


def article(title: str, url: str, date: datetime | None, route: str, date_kind: str,
            summary: str = "", *, source_country: str | None = None, language: str | None = None,
            target_url: str = "", linked_urls: tuple[str, ...] = ()) -> Article | None:
    title = clean_text(title)
    summary = clean_text(summary)
    url = canonical_url(url)
    status = incident_status(title, summary)
    if not (title and url and date and status):
        return None
    domain = publisher_id(url)
    cves = tuple(sorted({match.upper() for match in CVE.findall(f"{title} {summary}")}))
    links = tuple(dict.fromkeys(link for raw in (target_url, *linked_urls)
                                if (link := canonical_url(raw)) and link != url))
    return Article(title, url, FEED_PUBLISHERS.get(domain, domain), domain, date, date_kind,
                   route, status, cves, named_subjects(title), source_country, language,
                   links[0] if links else "", links)


class CommunityLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attributes = dict(attrs)
            href = attributes.get("href")
            if (href and "tag" not in (attributes.get("rel") or "").split()
                    and "mention" not in (attributes.get("class") or "").split()):
                self.urls.append(href)


def with_post_title(item: Article, title: str) -> Article:
    excerpt = shorten(clean_text(title), width=160, placeholder="…")
    return replace(item, title=excerpt or item.route, subjects=())


def parse_feed(payload: bytes, label: str, *, community: bool = False) -> list[Article]:
    root = ET.fromstring(payload)
    records = []
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        fields = {}
        for child in item:
            name = child.tag.rsplit("}", 1)[-1]
            if name == "link" and child.get("rel", "alternate") != "alternate":
                continue
            fields.setdefault(name, child.get("href") or "".join(child.itertext()).strip())
        published = fields.get("pubDate") or fields.get("published") or fields.get("date")
        summary = fields.get("description") or fields.get("summary") or fields.get("encoded") or fields.get("content") or ""
        mastodon = label.startswith("Mastodon · ")
        title = clean_text(summary) if mastodon else fields.get("title", "")
        links = CommunityLinks()
        if community:
            links.feed(fields.get("encoded") or summary)
        date_kind = "submitted" if mastodon else "published" if published else "updated"
        result = article(title, fields.get("link", ""), parse_date(published or fields.get("updated")),
                         f"RSS · {label}", date_kind, summary, linked_urls=tuple(links.urls))
        if result:
            records.append(with_post_title(result, title) if mastodon else result)
    return records


def fetch_feed(label: str, url: str, *, community: bool = False) -> list[Article]:
    headers = {"User-Agent": "WebRouter-Workshop-CyberNews/1.0"}
    with httpx.stream("GET", url, headers=headers, timeout=15, follow_redirects=True) as response:
        response.raise_for_status()
        payload = bytearray()
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > 2_000_000:
                raise ValueError("feed exceeded 2 MB")
    return parse_feed(payload, label, community=community)


def fetch_gdelt(days: int) -> list[Article]:
    params = {"query": GDELT_QUERY, "mode": "artlist", "format": "json",
              "timespan": f"{days}d", "maxrecords": 100, "sort": "DateDesc"}
    with WebRouter() as router:
        try:
            result = router.call_vendor("gdelt.doc.articles", params)
        except ProviderError as exc:
            # WebRouter vendor requests can carry the status only in their error message.
            if exc.status_code != 429 and not str(exc).startswith(f"[{exc.provider}] HTTP 429 from "):
                raise
            time.sleep(6)
            result = router.call_vendor("gdelt.doc.articles", params)
    rows = result.data.get("articles") if isinstance(result.data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("GDELT response did not contain an articles array")
    records = []
    for row in rows:
        item = article(row.get("title") or "", row.get("url") or "", parse_date(row.get("seendate")),
                       "GDELT", "indexed", source_country=row.get("sourcecountry"), language=row.get("language"))
        if item:
            records.append(item)
    return records


def fetch_search_fallback(days: int) -> list[Article]:
    recency = "day" if days == 1 else "week" if days <= 7 else "month"
    with WebRouter() as router:
        response = router.search(
            "recent public news reports worldwide about blocked hacking attempts, breaches, and ransomware incidents",
            provider="exa-mcp", recency=recency, max_results=20, timeout=20,
        )
    records = []
    for row in response.results:
        item = article(row.title, row.url, parse_date(str(row.published_date)) if row.published_date else None,
                       "WebRouter · exa-mcp", "search_dated", row.description or "")
        if item and not (item.publisher_id == "exa.ai" and urlsplit(item.url).path.startswith("/library/news/")):
            records.append(item)
    return records


def fetch_parallel_news(cutoff: datetime) -> list[Article]:
    query = (f"Independent local and regional news worldwide since {cutoff.date()} about named "
             "organizations reporting data breaches, ransomware incidents, or blocked cyberattacks. "
             "Find original publisher coverage in any language and include publication dates.")
    with WebRouter() as router:
        response = router.search(query, provider="parallel-mcp", max_results=20, timeout=20)
    records = []
    for row in response.results:
        date = str(row.published_date or "").strip()
        kind = "search_date" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else "search_dated"
        item = article(row.title, row.url, parse_date(date), "WebRouter · parallel-mcp", kind,
                       row.description or "")
        if item:
            records.append(item)
    return records


def fetch_hn(cutoff: datetime) -> list[Article]:
    with WebRouter() as router:
        result = router.call_vendor("hn-algolia.search_by_date", {
            "query": "ransomware", "tags": "story", "hitsPerPage": 30,
            "numericFilters": f"created_at_i>={int(cutoff.timestamp())}",
        })
    records = []
    for row in result.data.get("hits", []):
        item = article(row.get("title") or "", row.get("url") or "", parse_date(row.get("created_at")),
                       "Hacker News", "submitted")
        if item:
            records.append(item)
    return records


def fetch_kev() -> dict[str, dict]:
    with WebRouter() as router:
        result = router.call_vendor("cisa-kev.catalog.json")
    return {row["cveID"]: {"date_added": row["dateAdded"], "source": KEV_URL}
            for row in result.data["vulnerabilities"]}


def title_words(title: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", title).casefold()
    return re.findall(r"[^\W_]+", normalized)


def headline_key(item: Article) -> str:
    return " ".join(title_words(item.title))


def same_event(left: Article, right: Article) -> bool:
    days_apart = abs(left.date - right.date)
    if days_apart > timedelta(days=3):
        return False
    same_subject = bool(set(left.subjects) & set(right.subjects))
    if left.subjects and right.subjects and not same_subject:
        return False
    if left.cves and right.cves and not set(left.cves) & set(right.cves):
        return False
    if headline_key(left) == headline_key(right):
        return True
    left_types = set(ATTACK_TYPES.findall(left.title.casefold()))
    right_types = set(ATTACK_TYPES.findall(right.title.casefold()))
    if left_types and right_types and not left_types & right_types:
        return False
    statuses = {left.status, right.status}
    if "reported_attempt" in statuses and len(statuses) > 1:
        return False
    if days_apart <= timedelta(days=2) and same_subject and "reported_exploitation" not in statuses:
        if left_types & right_types or (DATA_INCIDENT.search(left.title) and DATA_INCIDENT.search(right.title)):
            return True
    if left.status != right.status:
        return False
    left_terms = set(title_words(left.title)) - STOP_WORDS
    right_terms = set(title_words(right.title)) - STOP_WORDS
    shared = left_terms & right_terms
    specific = {word for word in shared - GENERIC_WORDS if len(word) > 2 and not word.isdigit()}
    return len(specific) >= 3 and len(shared) / len(left_terms | right_terms) >= 0.5


def coverage(articles: list[Article], kev: dict[str, dict]) -> list[dict]:
    grouped = []
    ordered = sorted(articles, key=lambda item: (item.date, item.publisher_id, item.url))
    for item in ordered:
        matches = [group for group in grouped if all(same_event(item, member) for member in group)]
        if len(matches) == 1:
            matches[0].append(item)
        else:
            grouped.append([item])

    incidents = []
    for group in grouped:
        credited = set()
        headlines = set()
        for item in sorted(group, key=lambda item: (item.date_kind != "published", item.date, item.url)):
            key = headline_key(item)
            if key not in headlines:
                credited.add(item.publisher_id)
                headlines.add(key)
        cves = sorted({cve for item in group for cve in item.cves})
        incidents.append({
            "headline": group[0].title,
            "first_source_date": group[0].date.isoformat(),
            "latest_source_date": group[-1].date.isoformat(),
            "coverage_score": len(credited),
            "publisher_count": len({item.publisher_id for item in group}),
            "credited_publishers": sorted(credited),
            "statuses": sorted({item.status for item in group}),
            "cves": cves,
            "known_exploited": {cve: kev[cve] for cve in cves if cve in kev},
            "articles": [article_json(item) for item in group],
        })
    return sorted(incidents, key=lambda row: (row["coverage_score"], row["latest_source_date"]), reverse=True)


def article_json(item: Article) -> dict:
    result = asdict(item)
    result.pop("linked_urls")
    result["date"] = item.date.isoformat()
    return result


@dataclass(frozen=True)
class PartialIntake:
    articles: list[Article]
    warning: str


def records_to_articles(route, fetch):
    records = []
    try:
        for item in fetch():
            result = article(item.title, item.url, parse_date(item.date), route, item.date_kind,
                             item.summary, target_url=item.target_url, linked_urls=item.linked_urls)
            if result:
                records.append(with_post_title(result, item.display_title) if item.display_title else result)
    except cyber_sources.IncompleteSource as exc:
        if not records:
            raise
        return PartialIntake(records, str(exc))
    return records


def record_job(route, kind, fetch):
    return kind, partial(records_to_articles, route, fetch)


def feed_jobs(feeds, kind):
    return {f"RSS · {label}": (kind, partial(fetch_feed, label, url, community=kind == "lead"))
            for label, url in feeds.items()}


def additional_jobs(cutoff, now):
    jobs = {
        **feed_jobs(cyber_sources.PRIMARY_FEEDS, "primary"),
        **feed_jobs(cyber_sources.LEAD_FEEDS, "lead"),
        **{f"Bluesky · {label}": record_job(f"Bluesky · {label}", "lead",
                                           partial(cyber_sources.bluesky_author_feed, handle))
           for label, handle in cyber_sources.BLUESKY_ACCOUNTS.items()},
        "WebRouter · parallel-mcp": ("news", partial(fetch_parallel_news, cutoff)),
        "California AG breach notices": record_job(
            "California AG breach notices", "primary", partial(cyber_sources.california_breaches, cutoff)),
        "Washington AG breach notices": record_job(
            "Washington AG breach notices", "primary", partial(cyber_sources.washington_breaches, cutoff)),
    }
    skipped = {}
    brave_key = os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()
    if not brave_key:
        skipped["Brave News"] = {"status": "disabled", "reason": "Set BRAVE_SEARCH_API_KEY to enable"}
    elif os.environ.get("BRAVE_NEWS_STORAGE_APPROVED") != "1":
        skipped["Brave News"] = {"status": "disabled",
                                 "reason": "Set BRAVE_NEWS_STORAGE_APPROVED=1 after obtaining storage rights"}
    else:
        for region, query in cyber_sources.BRAVE_QUERIES.items():
            route = f"Brave News · {region}"
            jobs[route] = record_job(route, "news", partial(cyber_sources.brave_news, brave_key, cutoff, now, *query))
    optional = (
        ("Tavily News", "news", "TAVILY_API_KEY", cyber_sources.tavily_news, (cutoff, now)),
        ("X", "lead", "X_BEARER_TOKEN", cyber_sources.x_recent_search, ()),
        ("YouTube", "lead", "YOUTUBE_API_KEY", cyber_sources.youtube_search, (cutoff,)),
        ("Reddit", "lead", "REDDIT_ACCESS_TOKEN", cyber_sources.reddit_search,
         (os.environ.get("REDDIT_USER_AGENT", ""),)),
    )
    for route, kind, variable, fetch, args in optional:
        token = os.environ.get(variable, "").strip()
        if route == "Reddit" and token and not args[0].strip():
            skipped[route] = {"status": "disabled", "reason": "Set REDDIT_USER_AGENT for the approved app"}
        elif token:
            jobs[route] = record_job(route, kind, partial(fetch, token, *args))
        else:
            skipped[route] = {"status": "disabled", "reason": f"Set {variable} to enable"}
    return jobs, skipped


def window_contains(item: Article, cutoff: datetime, now: datetime) -> bool:
    if item.date_kind in {"notice_date", "search_date"}:
        return cutoff.date() <= item.date.date() <= now.date()
    return cutoff <= item.date <= now


def collect(now: datetime, days: int) -> dict:
    cutoff = now - timedelta(days=days)
    articles, leads, primary, kev = {}, {}, {}, {}
    extra, routes = additional_jobs(cutoff, now)
    jobs = {
        "GDELT": ("news", partial(fetch_gdelt, days)),
        "Hacker News": ("lead", partial(fetch_hn, cutoff)),
        "CISA KEV": ("catalog", fetch_kev),
        **feed_jobs(FEEDS, "news"),
        **extra,
    }
    destinations = {"news": articles, "lead": leads, "primary": primary}
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {route: (kind, pool.submit(fetch)) for route, (kind, fetch) in jobs.items()}
        for route, (kind, job) in pending.items():
            try:
                items = job.result()
                if kind == "catalog":
                    kev = items
                    routes[route] = {"status": "ok", "catalog_entries": len(kev)}
                    continue
                partial_intake = items if isinstance(items, PartialIntake) else None
                records = partial_intake.articles if partial_intake else items
                recent = [item for item in records if window_contains(item, cutoff, now)]
                if partial_intake:
                    routes[route] = {"status": "partial", "qualifying_records": len(recent),
                                     "warning": partial_intake.warning}
                else:
                    routes[route] = {"status": "ok", "qualifying_records": len(recent)}
                add_articles(destinations[kind], recent)
            except Exception as exc:
                routes[route] = source_error(exc)

    if routes["GDELT"]["status"] == "error":
        route = "WebRouter · exa-mcp"
        try:
            recent = [item for item in fetch_search_fallback(days) if window_contains(item, cutoff, now)]
            routes[route] = {"status": "ok", "qualifying_records": len(recent)}
            add_articles(articles, recent)
        except Exception as exc:
            routes[route] = source_error(exc)

    unmatched = {}
    for entry in leads.values():
        lead = entry["article"]
        targets = [destination[url] for destination in (articles, primary)
                   for url in (lead.url, *lead.linked_urls) if url in destination]
        for target in targets:
            target["discovered_via"].update(entry["discovered_via"])
        if not targets:
            key = lead.target_url if len(lead.linked_urls) == 1 else lead.url
            combined = unmatched.setdefault(key, {"article": lead, "discovered_via": set(), "other_urls": set()})
            combined["discovered_via"].update(entry["discovered_via"])
            if lead.url not in {combined["article"].url, combined["article"].target_url}:
                combined["other_urls"].add(lead.url)
    incidents = coverage([entry["article"] for entry in articles.values()], kev)
    for incident in incidents:
        for item in incident["articles"]:
            item["discovered_via"] = sorted(articles[item["url"]]["discovered_via"])
    return {"window": {"start": cutoff.isoformat(), "end": now.isoformat()}, "routes": routes,
            "incidents": incidents, "unmatched_social_leads": evidence_json(unmatched.values()),
            "primary_evidence": evidence_json(primary.values())}


def evidence_json(entries) -> list[dict]:
    ordered = sorted(entries, key=lambda entry: entry["article"].date, reverse=True)
    records = []
    for entry in ordered:
        data = {**article_json(entry["article"]), "discovered_via": sorted(entry["discovered_via"])}
        if entry.get("other_urls"):
            data["other_urls"] = sorted(entry["other_urls"])
        records.append(data)
    return records


def add_articles(entries: dict, articles: list[Article]) -> None:
    for item in articles:
        entry = entries.setdefault(item.url, {"article": item, "discovered_via": set()})
        entry["discovered_via"].add(item.route)


def source_error(exc: Exception) -> dict:
    error = str(exc).splitlines()[0] if str(exc).splitlines() else ""
    return {"status": "error", "error": f"{type(exc).__name__}: {error}"[:350]}


def write_report(report: dict, directory: Path) -> None:
    (directory / "incidents.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = Counter(row["coverage_score"] for row in report["incidents"])
    window = report["window"]
    lines = ["# Public cyber incident reports", "",
             f"UTC collection window {window['start']} to {window['end']}.", "",
             f"{len(report['incidents'])} candidate events from public reports. "
             f"{sum(count for score, count in counts.items() if score > 1)} have multiple credited sources.", "",
             "Coverage counts distinct publishers after collapsing identical headlines. "
             "Event matches and outcomes are provisional and based on headlines and feed summaries.", "",
             "| Score | Report | Status |", "| ---: | --- | --- |"]
    for row in report["incidents"]:
        primary = row["articles"][0]
        title = html.escape(primary["title"], quote=False)
        title = title.replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")
        url = primary["url"].replace("<", "%3C").replace(">", "%3E").replace("|", "%7C")
        statuses = ", ".join(status.replace("_", " ") for status in row["statuses"])
        lines.append(f"| {row['coverage_score']} | [{title}](<{url}>) | {statuses} |")
    lines.extend(["", "## Source intake", ""])
    for route, status in report["routes"].items():
        count = status.get("qualifying_records", status.get("catalog_entries"))
        summary = status.get("reason") or status.get("error") or f"{count} records"
        if warning := status.get("warning"):
            summary = f"{summary} · {warning}"
        lines.append(f"- {route} · {summary.splitlines()[0]}")
    lines.extend(["", f"Primary evidence: {len(report.get('primary_evidence', []))} records.",
                  f"Unmatched community leads: {len(report['unmatched_social_leads'])}. "
                  "The JSON includes all article links, discovery routes, and available CISA KEV context.", ""])
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, choices=range(1, 31), default=7, metavar="1–30")
    parser.add_argument("--output-root", type=Path, default=Path(__file__).resolve().parent / "results")
    args = parser.parse_args()
    report = collect(datetime.now(UTC), args.days)
    args.output_root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="cyber-news-", dir=args.output_root.resolve()))
    write_report(report, directory)
    print(f"{len(report['incidents'])} candidate events; report at {directory / 'report.md'}")
    return 0 if report["incidents"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
