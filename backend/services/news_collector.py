import email.utils
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote_plus

import feedparser
import requests
from bs4 import BeautifulSoup

from backend.extensions import db
from backend.models import NewsArticle

RSS_FEEDS_BY_TOPIC = {
    "Technology": [
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", "Worldwide"),
        ("The Verge", "https://www.theverge.com/rss/index.xml", "Worldwide"),
        ("TechCrunch", "https://techcrunch.com/feed/", "Worldwide"),
    ],
    "Artificial Intelligence": [
        ("MIT Technology Review AI", "https://www.technologyreview.com/topic/artificial-intelligence/feed", "Worldwide"),
        ("VentureBeat AI", "https://venturebeat.com/category/ai/feed/", "Worldwide"),
        ("Google News AI", "https://news.google.com/rss/search?q=artificial+intelligence+when:2d&hl=en-US&gl=US&ceid=US:en", "Worldwide"),
    ],
    "Cybersecurity": [
        ("BleepingComputer", "https://www.bleepingcomputer.com/feed/", "Worldwide"),
        ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", "Worldwide"),
        ("Krebs on Security", "https://krebsonsecurity.com/feed/", "Worldwide"),
    ],
    "Science": [
        ("ScienceDaily", "https://www.sciencedaily.com/rss/all.xml", "Worldwide"),
        ("BBC Science", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "Worldwide"),
        ("NASA Breaking News", "https://www.nasa.gov/rss/dyn/breaking_news.rss", "Worldwide"),
    ],
    "Business and Finance": [
        ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "Worldwide"),
        ("CNBC Top News", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "Worldwide"),
        ("Economic Times", "https://economictimes.indiatimes.com/rssfeedstopstories.cms", "India"),
    ],
    "Politics": [
        ("BBC Politics", "https://feeds.bbci.co.uk/news/politics/rss.xml", "UK"),
        ("NPR Politics", "https://feeds.npr.org/1014/rss.xml", "US"),
        ("Google News Politics", "https://news.google.com/rss/search?q=politics+government+policy+when:2d&hl=en-US&gl=US&ceid=US:en", "Worldwide"),
    ],
    "World Affairs": [
        ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "Worldwide"),
        ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "Worldwide"),
        ("NPR World", "https://feeds.npr.org/1004/rss.xml", "Worldwide"),
    ],
    "India News": [
        ("The Hindu National", "https://www.thehindu.com/news/national/feeder/default.rss", "India"),
        ("Indian Express", "https://indianexpress.com/section/india/feed/", "India"),
        ("Google News India", "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en", "India"),
    ],
    "Sports": [
        ("BBC Sport", "https://feeds.bbci.co.uk/sport/rss.xml", "Worldwide"),
        ("ESPN", "https://www.espn.com/espn/rss/news", "Worldwide"),
    ],
    "Entertainment": [
        ("BBC Entertainment", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml", "Worldwide"),
        ("Variety", "https://variety.com/feed/", "Worldwide"),
    ],
    "Health": [
        ("BBC Health", "https://feeds.bbci.co.uk/news/health/rss.xml", "Worldwide"),
        ("WHO News", "https://www.who.int/rss-feeds/news-english.xml", "Worldwide"),
    ],
    "Environment": [
        ("BBC Science & Environment", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "Worldwide"),
        ("Carbon Brief", "https://www.carbonbrief.org/feed/", "Worldwide"),
    ],
    "Startups": [
        ("TechCrunch Startups", "https://techcrunch.com/category/startups/feed/", "Worldwide"),
        ("YourStory", "https://yourstory.com/feed", "India"),
    ],
}

HEADERS = {
    "User-Agent": "NewscastBot/3.0 (+https://newscast.local; RSS News Aggregator)"
}


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(entry) -> datetime:
    for field in ("published_parsed", "updated_parsed"):
        val = entry.get(field)
        if val:
            try:
                return datetime.fromtimestamp(time.mktime(val), tz=timezone.utc)
            except Exception:
                pass
    for field in ("published", "updated"):
        raw = entry.get(field)
        if raw:
            try:
                dt = email.utils.parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except Exception:
                pass
    return datetime.now(timezone.utc)


def _extract_image(entry, raw_html: str = "") -> str:
    for key in ("media_content", "media_thumbnail"):
        items = entry.get(key) or []
        if items and isinstance(items, list) and items[0].get("url"):
            return items[0]["url"]
    for link in entry.get("links") or []:
        if str(link.get("type", "")).startswith("image/") and link.get("href"):
            return link["href"]
    for enc in entry.get("enclosures") or []:
        if str(enc.get("type", "")).startswith("image/") and enc.get("href"):
            return enc["href"]
    if raw_html:
        soup = BeautifulSoup(raw_html, "html.parser")
        img = soup.find("img")
        if img and img.get("src", "").startswith("http"):
            return img["src"]
    return ""


PAGE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; NewscastBot/3.0; +https://newscast.local)",
    "Accept": "text/html,application/xhtml+xml",
}
_META_IMAGE_RE = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](?:og:image(?::secure_url)?|twitter:image(?::src)?)[\"'][^>]*>",
    re.IGNORECASE,
)
_CONTENT_RE = re.compile(r"content=[\"']([^\"']+)[\"']", re.IGNORECASE)


def fetch_preview_image(url: str, timeout: float = 3.5) -> str:
    """The image a link preview would show (og:image / twitter:image), read from the page's <head>."""
    if not url or "news.google.com" in url:
        return ""
    try:
        with requests.get(url, headers=PAGE_HEADERS, timeout=timeout, stream=True, allow_redirects=True) as resp:
            if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", ""):
                return ""
            head = b""
            for chunk in resp.iter_content(16384):
                head += chunk
                if b"</head>" in head.lower() or len(head) > 400_000:
                    break
        html = head.decode(resp.encoding or "utf-8", errors="ignore")
        for tag in _META_IMAGE_RE.findall(html):
            m = _CONTENT_RE.search(tag)
            if m:
                img = m.group(1).strip().replace("&amp;", "&")
                if img.startswith("//"):
                    img = "https:" + img
                # Skip site-wide logos/default share images: a placeholder looks better than a logo.
                if img.startswith("http") and not re.search(r"og-image|logo|default|placeholder|/theme/|favicon", img, re.I):
                    return img[:990]
    except Exception:
        pass
    return ""


def fetch_rss_feed(url: str, source_name: str, category: str, geo_tag: str = "Worldwide", limit: int = 8) -> list[dict]:
    items = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=5)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        for entry in (parsed.entries or [])[:limit]:
            link = (entry.get("link") or "").strip()
            title = _clean_html(entry.get("title") or "")
            if not link or not title:
                continue
            raw_desc = entry.get("summary") or entry.get("description") or ""
            content_list = entry.get("content") or []
            raw_content = content_list[0].get("value", "") if content_list else ""
            desc = _clean_html(raw_desc)
            full_text = _clean_html(raw_content) or desc
            entry_source = source_name
            if entry.get("source") and isinstance(entry.get("source"), dict):
                entry_source = entry["source"].get("title") or source_name
            # Google News titles often end with " - Source Name"
            if "Google News" in source_name and " - " in title:
                parts = title.rsplit(" - ", 1)
                if len(parts[1]) < 45:
                    title, entry_source = parts[0].strip(), parts[1].strip()

            items.append(
                {
                    "headline": title[:490],
                    "description": desc[:1500],
                    "source": entry_source[:150],
                    "original_url": link[:990],
                    "publication_date": _parse_date(entry),
                    "author": (entry.get("author") or "")[:190],
                    "image_url": _extract_image(entry, raw_desc or raw_content)[:990],
                    "category": category,
                    "geo_tag": geo_tag,
                    "content": full_text[:4500],
                }
            )
        return items
    except Exception:
        return []


def fetch_article_body(url: str) -> str:
    """Best-effort clean text extraction from an article URL for deep-dive context."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
            tag.decompose()
        paragraphs = [
            p.get_text(" ", strip=True)
            for p in soup.find_all("p")
            if len(p.get_text(strip=True)) > 45
        ]
        return "\n\n".join(paragraphs[:18])[:6000]
    except Exception:
        return ""


def fetch_optional_newsapi(query: str, limit: int = 8) -> list[dict]:
    api_key = os.getenv("NEWSAPI_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://newsapi.org/v2/everything",
            params={"q": query, "language": "en", "sortBy": "publishedAt", "pageSize": limit, "apiKey": api_key},
            timeout=10,
        )
        resp.raise_for_status()
        articles = []
        for art in resp.json().get("articles") or []:
            if not art.get("url") or not art.get("title"):
                continue
            pub_raw = art.get("publishedAt")
            try:
                pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00")) if pub_raw else datetime.now(timezone.utc)
            except Exception:
                pub_dt = datetime.now(timezone.utc)
            articles.append(
                {
                    "headline": art["title"][:490],
                    "description": (art.get("description") or "")[:1500],
                    "source": (art.get("source", {}).get("name") or "NewsAPI")[:150],
                    "original_url": art["url"][:990],
                    "publication_date": pub_dt,
                    "author": (art.get("author") or "")[:190],
                    "image_url": (art.get("urlToImage") or "")[:990],
                    "category": "World Affairs",
                    "geo_tag": "Worldwide",
                    "content": (art.get("content") or art.get("description") or "")[:4500],
                }
            )
        return articles
    except Exception:
        return []


def fetch_optional_gnews(query: str, limit: int = 8) -> list[dict]:
    api_key = os.getenv("GNEWS_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://gnews.io/api/v4/search",
            params={"q": query, "lang": "en", "max": limit, "apikey": api_key},
            timeout=10,
        )
        resp.raise_for_status()
        articles = []
        for art in resp.json().get("articles") or []:
            if not art.get("url") or not art.get("title"):
                continue
            pub_raw = art.get("publishedAt")
            try:
                pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00")) if pub_raw else datetime.now(timezone.utc)
            except Exception:
                pub_dt = datetime.now(timezone.utc)
            articles.append(
                {
                    "headline": art["title"][:490],
                    "description": (art.get("description") or "")[:1500],
                    "source": (art.get("source", {}).get("name") or "GNews")[:150],
                    "original_url": art["url"][:990],
                    "publication_date": pub_dt,
                    "author": "",
                    "image_url": (art.get("image") or "")[:990],
                    "category": "World Affairs",
                    "geo_tag": "Worldwide",
                    "content": (art.get("content") or art.get("description") or "")[:4500],
                }
            )
        return articles
    except Exception:
        return []


def search_live_sources_for_query(query: str, limit: int = 8) -> list[dict]:
    """Searches Google News RSS + optional NewsAPI/GNews for additional reputable sources."""
    encoded = quote_plus(query)
    rss_url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
    results = fetch_rss_feed(rss_url, "Google News Search", "Research", "Worldwide", limit=limit)
    results.extend(fetch_optional_newsapi(query, limit=min(5, limit)))
    results.extend(fetch_optional_gnews(query, limit=min(5, limit)))

    seen = set()
    unique = []
    for item in results:
        if item["original_url"] not in seen:
            seen.add(item["original_url"])
            unique.append(item)
    return unique[:limit]


def collect_news_for_preferences(topics: list[str], geo_coverage: Optional[dict] = None, max_per_feed: int = 6) -> list[NewsArticle]:
    """Collects live news concurrently across selected topics and geographic locations."""
    selected_topics = topics or ["Technology", "Artificial Intelligence", "World Affairs"]
    tasks = []

    for topic in selected_topics[:8]:
        feeds = RSS_FEEDS_BY_TOPIC.get(topic, [])
        if not feeds:
            encoded = quote_plus(topic)
            feeds = [
                (
                    f"Google News {topic}",
                    f"https://news.google.com/rss/search?q={encoded}+when:2d&hl=en-US&gl=US&ceid=US:en",
                    "Worldwide",
                )
            ]
        for source_name, url, geo_tag in feeds[:2]:
            tasks.append((url, source_name, topic, geo_tag, max_per_feed))

    if geo_coverage:
        geo_locations = []
        for key in ("cities", "states", "countries"):
            for loc in geo_coverage.get(key) or []:
                if loc and loc.lower() != "worldwide":
                    geo_locations.append(loc)
        for loc in geo_locations[:3]:
            encoded = quote_plus(f"{loc} news")
            rss_url = f"https://news.google.com/rss/search?q={encoded}+when:3d&hl=en-US&gl=US&ceid=US:en"
            tasks.append((rss_url, f"Regional ({loc})", selected_topics[0], loc, 5))

    collected_dicts = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(fetch_rss_feed, url, src, topic, geo, lim)
            for url, src, topic, geo, lim in tasks
        ]
        if os.getenv("NEWSAPI_KEY", "").strip() and selected_topics:
            futures.append(pool.submit(fetch_optional_newsapi, " OR ".join(selected_topics[:3]), 6))
        for fut in as_completed(futures):
            try:
                collected_dicts.extend(fut.result() or [])
            except Exception:
                pass

    return _save_article_dicts(collected_dicts)


STOPWORDS = set("""a an the of on in at to for and or about from with by is are was were be been being this that these those its it's their his her new latest news story stories podcast episode today tonight yesterday recent recently current currently
update updates happening happened going whats what's tell me more info information right now this week
january february march april may june july august september october november december""".split())


def focus_keywords(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (query or "").lower())
    return [w for w in words if len(w) > 2 and w not in STOPWORDS and not re.fullmatch(r"(?:19|20)\d\d|\d+(?:st|nd|rd|th)?", w)]


def collect_news_for_query(query: str, days: int = 7, limit: int = 14) -> list[NewsArticle]:
    """Recent reporting about one specific story/event, ranked by how well it matches the request."""
    keywords = focus_keywords(query)
    q = quote_plus((" ".join(keywords) if keywords else query.strip())[:150])
    feeds = [
        (f"https://news.google.com/rss/search?q={q}+when:{days}d&hl=en-US&gl=US&ceid=US:en", "Worldwide"),
        (f"https://news.google.com/rss/search?q={q}+when:{days}d&hl=en-IN&gl=IN&ceid=IN:en", "India"),
    ]
    label = query.strip()[:90]
    collected = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for fut in as_completed([pool.submit(fetch_rss_feed, url, "Google News", label, geo, limit) for url, geo in feeds]):
            try:
                collected.extend(fut.result() or [])
            except Exception:
                pass
    seen = set()
    scored = []
    for item in collected:
        key = re.sub(r"\W+", " ", item["headline"].lower()).strip()
        if key in seen:
            continue
        seen.add(key)
        text = f"{item['headline']} {item.get('description', '')}".lower()
        score = sum(1 for k in keywords if k in text)
        # Require a real match: at least half the meaningful words (min 1) must appear.
        if score >= max(1, (len(keywords) + 1) // 2):
            scored.append((score, item))
    scored.sort(key=lambda x: -x[0])
    return _save_article_dicts([item for _, item in scored[:limit]])


def _save_article_dicts(collected_dicts: list[dict]) -> list[NewsArticle]:
    saved_articles = []
    for item in collected_dicts:
        existing = NewsArticle.query.filter_by(original_url=item["original_url"]).first()
        if existing:
            saved_articles.append(existing)
            continue
        art = NewsArticle(
            headline=item["headline"],
            description=item["description"],
            source=item["source"],
            original_url=item["original_url"],
            publication_date=item["publication_date"],
            author=item["author"],
            image_url=item["image_url"],
            category=item["category"],
            geo_tag=item["geo_tag"],
            content=item["content"],
        )
        db.session.add(art)
        saved_articles.append(art)

    db.session.commit()
    return saved_articles

