"""Module 2: Generate a personalized daily briefing using Gemini (with rule-based fallback)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from google import genai
from google.genai import types

from config import AgentConfig

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = (
    "You are a friendly personal assistant. Write a short, practical daily "
    "briefing for the user based ONLY on the data provided. Do not invent numbers."
)

REQUIRED_KEYS = (
    "summary",
    "carry_list",
    "precautions",
    "international_news",
    "india_news",
    "closing",
)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)


class BriefingGenerationError(RuntimeError):
    """Raised when Gemini fails to return a valid structured briefing."""


def _strip_code_fences(raw_text: str) -> str:
    """Remove surrounding markdown code fences from model output if present."""
    cleaned = raw_text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


def _normalize_str_list(raw_items: Any, field_name: str) -> list[str]:
    """Validate that ``raw_items`` is a JSON array and normalize elements to strings."""
    if not isinstance(raw_items, list):
        raise BriefingGenerationError(f"'{field_name}' must be a JSON array.")
    normalized: list[str] = []
    for item in raw_items:
        if isinstance(item, dict):
            text = str(item.get("summary") or item.get("text") or item.get("title") or "").strip()
        else:
            text = str(item).strip()
        if text:
            normalized.append(text)
    return normalized


def parse_briefing_json(raw_text: str) -> dict[str, Any]:
    """Parse and validate Gemini's JSON response against required briefing keys.

    Args:
        raw_text: Raw text returned by Gemini.

    Returns:
        Normalized dictionary with keys ``summary``, ``carry_list``,
        ``precautions``, ``international_news``, ``india_news``, ``closing``,
        and ``source``.

    Raises:
        BriefingGenerationError: If text is not valid JSON or misses required fields.
    """
    cleaned = _strip_code_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BriefingGenerationError(f"Invalid JSON from Gemini: {exc}") from exc

    if not isinstance(parsed, dict):
        raise BriefingGenerationError("Gemini response JSON must be an object.")

    missing = [key for key in REQUIRED_KEYS if key not in parsed]
    if missing:
        raise BriefingGenerationError(f"Gemini JSON missing keys: {', '.join(missing)}")

    summary = str(parsed["summary"]).strip()
    closing = str(parsed["closing"]).strip()

    carry_list = _normalize_str_list(parsed["carry_list"], "carry_list")
    precautions = _normalize_str_list(parsed["precautions"], "precautions")
    international_news = _normalize_str_list(parsed["international_news"], "international_news")
    india_news = _normalize_str_list(parsed["india_news"], "india_news")

    if not summary or not closing:
        raise BriefingGenerationError("Gemini returned empty required text fields.")

    return {
        "summary": summary,
        "carry_list": carry_list,
        "precautions": precautions,
        "international_news": international_news,
        "india_news": india_news,
        "closing": closing,
        "source": "gemini",
    }


def _build_prompt(data: dict[str, Any]) -> str:
    """Build the user prompt instructing Gemini to output strict JSON."""
    compact_data = json.dumps(data, indent=2, ensure_ascii=False)
    return (
        "Based ONLY on the live weather, air quality, and news data below, "
        "write a practical daily briefing.\n\n"
        "Requirements:\n"
        "1. summary: Current weather summary in one friendly sentence.\n"
        "2. carry_list: Array of short checklist items for what to carry or wear "
        "(e.g., umbrella, raincoat, sunscreen, water bottle, mask, light jacket) "
        "based on rain probability, temperature, UV, and AQI.\n"
        "3. precautions: Array of practical safety and preparation tips. "
        "If rain or thunderstorm is present/likely, include practical rain precautions "
        "(waterproof bag, avoid waterlogged areas, keep phone charged). "
        "If extreme heat (>=35C or high UV), include hydration and sun protection. "
        "If poor AQI (>100), include mask advice. "
        "If conditions are clear/pleasant, include a short positive note.\n"
        "4. international_news: Array of strings, one for each item in news.international "
        "in the same order. Summarize each news item in ONE short sentence using ONLY the "
        "title and description provided. Do not invent facts. If news.international is empty, "
        "return [].\n"
        "5. india_news: Array of strings, one for each item in news.india "
        "in the same order. Summarize each news item in ONE short sentence using ONLY the "
        "title and description provided. Do not invent facts. If news.india is empty, "
        "return [].\n"
        "6. closing: A warm one-line closing.\n\n"
        "Return STRICT JSON ONLY (no markdown fences, no extra commentary) with exact keys:\n"
        '{"summary": "...", "carry_list": ["..."], "precautions": ["..."], '
        '"international_news": ["..."], "india_news": ["..."], "closing": "..."}\n\n'
        f"DATA:\n{compact_data}"
    )


def build_fallback_briefing(data: dict[str, Any]) -> dict[str, Any]:
    """Generate a deterministic rule-based briefing when Gemini is unavailable.

    Args:
        data: Combined dictionary returned by ``fetch_all_data``.

    Returns:
        Briefing dictionary matching the Gemini output schema.
    """
    location = data.get("location", {})
    weather = data.get("weather", {})
    aqi = data.get("air_quality")
    news = data.get("news") or {}

    city = location.get("city", "your area")
    condition = str(weather.get("condition") or "Unknown conditions")
    temp = weather.get("temperature_c")
    feels_like = weather.get("feels_like_c")
    rain_prob = weather.get("max_rain_prob_12h_pct")
    precip = weather.get("precipitation_mm") or 0
    uv = weather.get("uv_index")
    uv_max = weather.get("uv_index_max")
    effective_uv = uv if uv is not None else uv_max
    weather_code = weather.get("weather_code")

    temp_str = f"{temp}°C" if temp is not None else "unavailable temperature"
    feels_str = f" (feels like {feels_like}°C)" if feels_like is not None else ""
    summary = f"In {city}, it is currently {condition.lower()} at {temp_str}{feels_str}."

    is_storm = weather_code in {95, 96, 99}
    is_rainy = (
        is_storm
        or (weather_code in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82})
        or (rain_prob is not None and rain_prob >= 40)
        or (precip > 0)
    )
    is_hot = temp is not None and temp >= 35
    is_cool = temp is not None and temp < 20
    high_uv = effective_uv is not None and effective_uv >= 6
    poor_aqi = isinstance(aqi, dict) and (aqi.get("us_aqi") or 0) > 100

    carry_list: list[str] = []
    precautions: list[str] = []

    if is_rainy:
        carry_list.extend(["Umbrella or raincoat", "Waterproof bag or pouch for electronics"])
        precautions.extend(
            [
                "Keep electronics and documents in a waterproof bag before heading out.",
                "Avoid low-lying or waterlogged areas and keep your phone charged.",
            ]
        )
        if is_storm:
            precautions.append("Stay indoors away from open areas and tall trees during thunderstorm activity.")

    if is_hot or high_uv:
        carry_list.extend(["Water bottle", "Sunscreen (SPF 30+)", "Sunglasses or cap"])
        precautions.append("Stay hydrated and limit direct sun exposure during peak heat/UV hours.")
    elif temp is not None and temp >= 28:
        carry_list.append("Bottle of water")

    if is_cool:
        carry_list.append("Light jacket or sweater")

    if poor_aqi:
        carry_list.append("N95/KN95 mask")
        precautions.append(
            f"Air quality is {aqi.get('category', 'elevated')} (US AQI {aqi.get('us_aqi')}); "
            "wear a mask outdoors and reduce strenuous outdoor activity."
        )

    if not carry_list:
        carry_list.extend(["Water bottle", "Comfortable breathable clothing"])

    if not precautions:
        precautions.append("Conditions look pleasant today—enjoy your day and stay aware of your surroundings.")

    intl_news = [
        str(item["title"]).strip()
        for item in (news.get("international") or [])
        if isinstance(item, dict) and item.get("title")
    ]
    india_news = [
        str(item["title"]).strip()
        for item in (news.get("india") or [])
        if isinstance(item, dict) and item.get("title")
    ]

    closing = "Have a safe, informed, and productive rest of your day!"

    return {
        "summary": summary,
        "carry_list": carry_list,
        "precautions": precautions,
        "international_news": intl_news,
        "india_news": india_news,
        "closing": closing,
        "source": "fallback",
    }


def generate_briefing(
    data: dict[str, Any],
    config: AgentConfig,
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Generate a structured daily briefing via Gemini, falling back to rules on failure.

    Args:
        data: Combined weather, air quality, location, and news data.
        config: Validated agent configuration.
        raise_on_error: When True, re-raise errors so an external orchestrator can
            retry before invoking ``build_fallback_briefing``.

    Returns:
        Dictionary with ``summary``, ``carry_list``, ``precautions``,
        ``international_news``, ``india_news``, ``closing``, and ``source``.
    """
    try:
        client = genai.Client(api_key=config.gemini_api_key)
        response = client.models.generate_content(
            model=config.gemini_model,
            contents=_build_prompt(data),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                temperature=0.3,
            ),
        )
        raw_text = response.text or ""
        briefing = parse_briefing_json(raw_text)
        logger.info("Generated briefing via Gemini model '%s'.", config.gemini_model)
        return briefing
    except Exception as exc:
        logger.warning("Gemini briefing generation failed (%s).", type(exc).__name__)
        if raise_on_error:
            raise BriefingGenerationError(f"Gemini generation failed: {exc}") from exc
        logger.info("Using rule-based fallback briefing.")
        return build_fallback_briefing(data)
