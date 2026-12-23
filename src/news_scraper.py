"""Public news, geopolitics, and historical data scraper (RSS + HTML + Wikipedia REST)."""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit

import requests

from src.config import Settings
from src.db import HistoryDB
from src.safety_filter import is_safe_candidate, safe_topic_score


USER_AGENT = "ParallaxPulseDocumentaryBot/1.0 (+https://github.com/ujvamsi23-create/auto-vid-gen)"


@dataclass
class NewsDossier:
    """Grounded public-source research dossier for long-form documentary scripts."""

    topic: str
    headline: str
    category: str  # "geopolitics" | "current_affairs" | "history"
    source_name: str
    source_url: str
    published_at: str
    summary_facts: list[str]
    region_hint: str = "GLOBAL"


class _ArticleParagraphParser(HTMLParser):
    """Lightweight stdlib HTML extractor for public news article body paragraphs."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_p = False
        self._buf: list[str] = []
        self.paragraphs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style", "nav", "header", "footer", "aside", "noscript"}:
            self._skip_depth += 1
        elif t == "p" and self._skip_depth == 0:
            self._in_p = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"script", "style", "nav", "header", "footer", "aside", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "p" and self._in_p:
            text = " ".join(html.unescape("".join(self._buf)).split())
            if len(text) >= 65 and not text.lower().startswith(("copyright", "read more", "sign up", "subscribe")):
                self.paragraphs.append(text)
            self._in_p = False
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_p and self._skip_depth == 0:
            self._buf.append(data)


def extract_article_paragraphs(html_text: str, max_paragraphs: int = 8) -> list[str]:
    """Extract clean body paragraphs from public HTML without external parsers."""
    parser = _ArticleParagraphParser()
    parser.feed(html_text)
    parser.close()
    return parser.paragraphs[:max_paragraphs]


def _clean_text(raw: str) -> str:
    stripped = re.sub(r"<[^>]+>", " ", html.unescape(raw or ""))
    return " ".join(stripped.split()).strip()


def _infer_region(text: str) -> str:
    lower = text.lower()
    mapping = [
        ("MIDDLE EAST", ("iran", "israel", "gaza", "syria", "saudi", "yemen", "red sea", "hormuz", "lebanon")),
        ("INDO-PACIFIC", ("china", "taiwan", "india", "japan", "korea", "south china sea", "philippines", "pacific")),
        ("EUROPE", ("ukraine", "russia", "nato", "eu", "europe", "germany", "france", "uk", "britain", "london")),
        ("AMERICAS", ("united states", "u.s.", "washington", "canada", "brazil", "mexico", "latin america")),
        ("AFRICA", ("sudan", "africa", "sahel", "ethiopia", "egypt", "nigeria", "congo", "kenya")),
    ]
    for region, keywords in mapping:
        if any(k in lower for k in keywords):
            return region
    return "GLOBAL"


class PublicNewsScraper:
    """Scrapes public world-news RSS + article pages and Wikipedia historical feeds."""

    def __init__(self, settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
        self.settings = settings
        self.db = db
        self.logger = logger

    def _http_get(self, url: str, timeout: int = 7) -> requests.Response:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
        return resp

    @staticmethod
    def parse_feed_items(xml_text: str, source_url: str, limit: int = 8) -> list[dict[str, str]]:
        """Parse RSS 2.0 or Atom feed items into normalized dicts."""
        root = ET.fromstring(xml_text)
        host = urlsplit(source_url).netloc or source_url
        items: list[dict[str, str]] = []

        for item in root.findall(".//item"):
            title = _clean_text(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            desc = _clean_text(item.findtext("description") or "")
            pub = _clean_text(item.findtext("pubDate") or "")
            if title and link:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "summary": desc,
                        "published_at": pub,
                        "source_name": host,
                    }
                )
            if len(items) >= limit:
                return items

        atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", atom_ns):
            title = _clean_text(entry.findtext("atom:title", namespaces=atom_ns) or "")
            link_el = entry.find("atom:link", atom_ns)
            link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            summary = _clean_text(entry.findtext("atom:summary", namespaces=atom_ns) or "")
            pub = _clean_text(entry.findtext("atom:updated", namespaces=atom_ns) or "")
            if title and link:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "summary": summary,
                        "published_at": pub,
                        "source_name": host,
                    }
                )
            if len(items) >= limit:
                break
        return items

    def _scrape_news_dossier(self, item: dict[str, str], category: str) -> NewsDossier:
        facts: list[str] = []
        if item["summary"]:
            facts.append(item["summary"])
        try:
            art_resp = self._http_get(item["url"], timeout=7)
            paragraphs = extract_article_paragraphs(art_resp.text, max_paragraphs=7)
            for p in paragraphs:
                if p not in facts and is_safe_candidate(p):
                    facts.append(p)
        except Exception as exc:
            self.logger.warning("Article body scrape skipped for %s (%s); using RSS summary.", item["url"], exc)

        combined_text = f"{item['title']} {' '.join(facts)}"
        return NewsDossier(
            topic=item["title"],
            headline=item["title"],
            category=category,
            source_name=item["source_name"],
            source_url=item["url"],
            published_at=item["published_at"] or datetime.now().strftime("%Y-%m-%d"),
            summary_facts=facts[:8],
            region_hint=_infer_region(combined_text),
        )

    def _fetch_wikipedia_history_dossier(self, skip_topics: set[str]) -> NewsDossier | None:
        now = datetime.now()
        url = f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{now.month:02d}/{now.day:02d}"
        resp = self._http_get(url, timeout=7)
        events = resp.json().get("events", [])
        # Prefer significant geopolitical/historical events with linked Wikipedia pages
        for event in events:
            text = _clean_text(event.get("text", ""))
            year = event.get("year")
            pages = event.get("pages") or []
            if not text or not pages:
                continue
            if not is_safe_candidate(text):
                continue
            title_candidate = f"{year}: {text[:95]}"
            if title_candidate in skip_topics or self.db.is_duplicate_topic(title_candidate):
                continue

            lead_page = pages[0]
            page_title = str(lead_page.get("titles", {}).get("normalized") or lead_page.get("title") or "")
            # The event headline can be neutral while the linked article contains
            # material that will repeatedly fail the chapter checks.
            if not is_safe_candidate(f"{page_title} {lead_page.get('normalizedtitle', '')} {lead_page.get('extract', '')}"):
                continue
            page_url = (
                lead_page.get("content_urls", {}).get("desktop", {}).get("page")
                or f"https://en.wikipedia.org/wiki/{quote(page_title.replace(' ', '_'))}"
            )
            facts = [f"On {now.strftime('%B %d')}, {year}: {text}"]
            if lead_page.get("extract"):
                facts.append(_clean_text(lead_page["extract"]))

            # Pull richer summary from Wikipedia REST page summary
            if page_title:
                try:
                    sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(page_title.replace(' ', '_'))}"
                    sum_data = self._http_get(sum_url, timeout=6).json()
                    extract = _clean_text(sum_data.get("extract", ""))
                    if extract and extract not in facts:
                        facts.append(extract)
                except Exception:
                    pass

            if not is_safe_candidate(" ".join(facts)):
                continue
            return NewsDossier(
                topic=title_candidate,
                headline=f"On This Day ({year}): {lead_page.get('normalizedtitle') or page_title or text[:60]}",
                category="history",
                source_name="en.wikipedia.org",
                source_url=page_url,
                published_at=f"{year}-{now.month:02d}-{now.day:02d}",
                summary_facts=facts[:6],
                region_hint=_infer_region(" ".join(facts)),
            )
        return None

    def gather_dossier(self, prefer_category: str = "auto") -> NewsDossier:
        """Select one non-duplicate current-affairs, geopolitical, or historical dossier."""
        recent_set = set(self.db.get_recent_topics(limit=100))

        # Alternate between live world news/geopolitics and historical deep dives
        if prefer_category == "auto":
            prefer_category = "history" if (len(recent_set) % 3 == 2) else "geopolitics"

        recent_set.update(self.db.deferred_documentaries())
        if prefer_category == "history":
            try:
                hist = self._fetch_wikipedia_history_dossier(recent_set)
                if hist is not None:
                    self.logger.info("Selected historical dossier from Wikipedia: %s", hist.headline)
                    return hist
            except Exception as exc:
                self.logger.warning("Wikipedia OnThisDay fetch failed (%s); falling back to news RSS.", exc)

        urls = [u.strip() for u in self.settings.news_feed_urls.split(",") if u.strip()]
        candidates: list[dict[str, str]] = []
        for feed_url in urls:
            try:
                resp = self._http_get(feed_url, timeout=7)
                candidates.extend(self.parse_feed_items(resp.text, feed_url, limit=6))
            except Exception as exc:
                self.logger.warning("News feed skipped (%s): %s", feed_url, exc)

        # Require both clean safety check and constructive trade/diplomacy/infrastructure/science relevance.
        candidates = [
            item for item in candidates
            if is_safe_candidate(f"{item['title']} {item['summary']}")
            and safe_topic_score(f"{item['title']} {item['summary']}") >= 1
        ]
        candidates.sort(
            key=lambda item: safe_topic_score(f"{item['title']} {item['summary']}"),
            reverse=True,
        )

        for item in candidates:
            if item["title"] in recent_set or self.db.is_duplicate_topic(item["title"]):
                continue
            dossier = self._scrape_news_dossier(item, category="geopolitics" if safe_topic_score(item["title"]) > 0 else "current_affairs")
            if not is_safe_candidate(" ".join(dossier.summary_facts)):
                continue
            self.logger.info("Scraped safe %s dossier from %s: %s", dossier.category, dossier.source_name, dossier.headline)
            return dossier

        # Final fallback to historical feed if all news items were already covered
        hist = self._fetch_wikipedia_history_dossier(recent_set)
        if hist is not None:
            return hist
        raise RuntimeError("No fresh non-duplicate news or historical dossiers available from configured sources.")
