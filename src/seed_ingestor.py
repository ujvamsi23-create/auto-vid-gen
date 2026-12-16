"""Lightweight RSS / Atom seed ingestor for fresh sci-fi & science story inspiration."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

import requests

from src.config import Settings


class SeedIngestor:
    """Fetches recent headlines/summaries from configured RSS feeds as creative inspiration seeds."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    @staticmethod
    def parse_rss_xml(xml_text: str, limit: int = 8) -> list[str]:
        """Extract concise seed strings from RSS 2.0 or Atom feeds using stdlib ElementTree."""
        root = ET.fromstring(xml_text)
        seeds: list[str] = []

        # RSS 2.0: channel/item
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            desc = (item.findtext("description") or "").strip()
            if title:
                snippet = " ".join(desc.split())[:180]
                seeds.append(f"{title} — {snippet}" if snippet else title)
            if len(seeds) >= limit:
                return seeds

        # Atom fallback: {http://www.w3.org/2005/Atom}entry
        atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", atom_ns):
            title = (entry.findtext("atom:title", namespaces=atom_ns) or "").strip()
            summary = (entry.findtext("atom:summary", namespaces=atom_ns) or "").strip()
            if title:
                snippet = " ".join(summary.split())[:180]
                seeds.append(f"{title} — {snippet}" if snippet else title)
            if len(seeds) >= limit:
                break

        return seeds

    def fetch_inspiration_seeds(self, limit_per_feed: int = 4) -> list[str]:
        """Fetch inspiration seeds from RSS_FEED_URLS; returns empty list on network failures."""
        urls = [u.strip() for u in self.settings.rss_feed_urls.split(",") if u.strip()]
        if not urls:
            return []

        collected: list[str] = []
        for url in urls:
            try:
                resp = requests.get(url, timeout=10, headers={"User-Agent": "auto-vid-gen/1.0"})
                resp.raise_for_status()
                parsed = self.parse_rss_xml(resp.text, limit=limit_per_feed)
                collected.extend(parsed)
            except Exception as exc:
                self.logger.warning("RSS seed fetch skipped for %s: %s", url, exc)

        self.logger.info("Fetched %d inspiration seeds from %d RSS feed(s).", len(collected), len(urls))
        return collected
