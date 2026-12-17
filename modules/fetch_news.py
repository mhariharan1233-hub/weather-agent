"""Module 1b: Fetch top international and India news from free RSS feeds."""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

import requests

from config import (
    INDIA_NEWS_FALLBACK_URL,
    INDIA_NEWS_FEED_URL,
    INTL_NEWS_FALLBACK_URL,
    INTL_NEWS_FEED_URL,
)

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10
MAX_ITEMS_PER_CATEGORY = 2

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _strip_html(raw_text: str) -> str:
    """Remove HTML tags, unescape entities, and collapse to a single clean line."""
    if not raw_text:
        return ""
    unescaped = html.unescape(raw_text)
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return _WHITESPACE_RE.sub(" ", no_tags).strip()


def _parse_rss_items(xml_text: str, default_source: str, limit: int = MAX_ITEMS_PER_CATEGORY) -> list[dict[str, str]]:
    """Parse RSS XML text and return up to ``limit`` normalized news items."""
    root = ET.fromstring(xml_text)

    channel = root.find("channel")
    if channel is None:
        return []

    channel_title = (channel.findtext("title") or "").strip()
    source_name = _strip_html(channel_title) or default_source

    items: list[dict[str, str]] = []
    for item_el in channel.findall("item"):
        title = _strip_html(item_el.findtext("title") or "")
        link = (item_el.findtext("link") or "").strip()
        description = _strip_html(item_el.findtext("description") or "")

        if not title or not link:
            continue

        items.append(
            {
                "title": title,
                "description": description or title,
                "link": link,
                "source": source_name,
            }
        )
        if len(items) >= limit:
            break

    return items


def _fetch_feed_with_fallback(
    primary_url: str,
    fallback_url: str,
    default_source: str,
    category_label: str,
    limit: int = MAX_ITEMS_PER_CATEGORY,
) -> list[dict[str, str]]:
    """Fetch an RSS feed with a fallback URL; return empty list if both fail."""
    headers = {"User-Agent": "DailyWeatherNewsAgent/1.0"}

    for attempt_label, url in (("primary", primary_url), ("fallback", fallback_url)):
        try:
            response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            items = _parse_rss_items(response.text, default_source=default_source, limit=limit)
            if items:
                logger.info(
                    "Fetched %d %s news items from %s feed (%s).",
                    len(items),
                    category_label,
                    attempt_label,
                    items[0]["source"],
                )
                return items
            logger.warning("%s %s news feed returned no items (%s).", category_label, attempt_label, url)
        except (requests.RequestException, ET.ParseError, ValueError) as exc:
            logger.warning(
                "%s %s news feed failed (%s): %s",
                category_label,
                attempt_label,
                url,
                exc,
            )

    logger.warning("Both primary and fallback %s news feeds failed; returning empty list.", category_label)
    return []


def fetch_all_news(limit: int = MAX_ITEMS_PER_CATEGORY) -> dict[str, list[dict[str, str]]]:
    """Fetch top international and India news items from configured RSS feeds.

    Args:
        limit: Maximum number of items per category (default 2).

    Returns:
        Dictionary with ``international`` and ``india`` lists of news dicts.
    """
    international = _fetch_feed_with_fallback(
        primary_url=INTL_NEWS_FEED_URL,
        fallback_url=INTL_NEWS_FALLBACK_URL,
        default_source="BBC News",
        category_label="international",
        limit=limit,
    )
    india = _fetch_feed_with_fallback(
        primary_url=INDIA_NEWS_FEED_URL,
        fallback_url=INDIA_NEWS_FALLBACK_URL,
        default_source="The Hindu",
        category_label="India",
        limit=limit,
    )
    return {
        "international": international,
        "india": india,
    }
