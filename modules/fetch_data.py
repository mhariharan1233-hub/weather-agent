"""Module 1: Fetch configured location, live weather, air quality, and news data."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

import requests

from config import AgentConfig, get_timezone
from modules.fetch_news import fetch_all_news

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10

WMO_WEATHER_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def weather_code_to_text(code: Optional[int]) -> str:
    """Convert a WMO weather code to a human-readable condition string."""
    if code is None:
        return "Unknown"
    return WMO_WEATHER_CODES.get(int(code), f"Weather code {code}")


def classify_aqi(us_aqi: Optional[float]) -> str:
    """Classify US AQI value into a standard health category."""
    if us_aqi is None:
        return "Unavailable"
    if us_aqi <= 50:
        return "Good"
    if us_aqi <= 100:
        return "Moderate"
    if us_aqi <= 150:
        return "Unhealthy for Sensitive Groups"
    if us_aqi <= 200:
        return "Unhealthy"
    if us_aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def fetch_location(config: AgentConfig) -> dict[str, Any]:
    """Return the configured fallback location (no IP geolocation).

    Args:
        config: Validated agent configuration with fallback coordinates.

    Returns:
        Dictionary with ``latitude``, ``longitude``, ``city``, and ``source``.
    """
    logger.info("Using configured location: %s", config.fallback_city)
    return {
        "latitude": config.fallback_lat,
        "longitude": config.fallback_lon,
        "city": config.fallback_city,
        "source": "fallback",
    }


def fetch_weather(latitude: float, longitude: float, timezone: str) -> dict[str, Any]:
    """Fetch current, next-12-hour, and daily weather data from Open-Meteo.

    Args:
        latitude: Location latitude.
        longitude: Location longitude.
        timezone: IANA timezone name (e.g. ``Asia/Kolkata``).

    Returns:
        Structured weather dictionary.
    """
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": (
            "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "precipitation,weather_code,wind_speed_10m,uv_index"
        ),
        "hourly": "precipitation_probability,temperature_2m",
        "daily": (
            "temperature_2m_max,temperature_2m_min,precipitation_sum,"
            "sunrise,sunset,uv_index_max"
        ),
        "timezone": timezone,
        "forecast_days": 2,
    }
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params=params,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()

    current = payload.get("current", {})
    hourly = payload.get("hourly", {})
    daily = payload.get("daily", {})

    weather_code = current.get("weather_code")
    condition = weather_code_to_text(weather_code)

    # Slice the next 12 hours starting from the current local hour
    now_local = datetime.now(get_timezone(timezone))
    current_hour_prefix = now_local.strftime("%Y-%m-%dT%H:00")
    hourly_times: list[str] = hourly.get("time", []) or []
    hourly_rain_probs: list[Optional[float]] = hourly.get("precipitation_probability", []) or []
    hourly_temps: list[Optional[float]] = hourly.get("temperature_2m", []) or []

    start_idx = 0
    for idx, ts in enumerate(hourly_times):
        if ts >= current_hour_prefix:
            start_idx = idx
            break

    next_12h: list[dict[str, Any]] = []
    for idx in range(start_idx, min(start_idx + 12, len(hourly_times))):
        next_12h.append(
            {
                "time": hourly_times[idx],
                "temperature_c": hourly_temps[idx] if idx < len(hourly_temps) else None,
                "precipitation_probability_pct": (
                    hourly_rain_probs[idx] if idx < len(hourly_rain_probs) else None
                ),
            }
        )

    rain_probs_valid = [
        item["precipitation_probability_pct"]
        for item in next_12h
        if item["precipitation_probability_pct"] is not None
    ]
    max_rain_prob_12h = max(rain_probs_valid) if rain_probs_valid else None

    def _first(key: str) -> Any:
        values = daily.get(key)
        if isinstance(values, list) and values:
            return values[0]
        return None

    return {
        "temperature_c": current.get("temperature_2m"),
        "feels_like_c": current.get("apparent_temperature"),
        "humidity_pct": current.get("relative_humidity_2m"),
        "precipitation_mm": current.get("precipitation"),
        "weather_code": weather_code,
        "condition": condition,
        "wind_speed_kmh": current.get("wind_speed_10m"),
        "uv_index": current.get("uv_index"),
        "temp_max_c": _first("temperature_2m_max"),
        "temp_min_c": _first("temperature_2m_min"),
        "precipitation_sum_mm": _first("precipitation_sum"),
        "sunrise": _first("sunrise"),
        "sunset": _first("sunset"),
        "uv_index_max": _first("uv_index_max"),
        "max_rain_prob_12h_pct": max_rain_prob_12h,
        "next_12h": next_12h,
    }


def fetch_air_quality(
    latitude: float,
    longitude: float,
    timezone: str,
) -> Optional[dict[str, Any]]:
    """Fetch current US AQI and PM2.5 from Open-Meteo Air Quality API.

    Returns ``None`` if the air quality API fails so weather still succeeds.
    """
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "us_aqi,pm2_5",
        "timezone": timezone,
    }
    try:
        response = requests.get(
            "https://air-quality-api.open-meteo.com/v1/air-quality",
            params=params,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        current = response.json().get("current", {})
        us_aqi = current.get("us_aqi")
        pm2_5 = current.get("pm2_5")
        return {
            "us_aqi": us_aqi,
            "pm2_5": pm2_5,
            "category": classify_aqi(us_aqi),
        }
    except (requests.RequestException, ValueError, TypeError) as exc:
        logger.warning("Air quality lookup failed (%s); continuing without AQI.", exc)
        return None


def fetch_all_data(config: AgentConfig) -> dict[str, Any]:
    """Fetch location, weather, air quality, and news into a single dictionary.

    Args:
        config: Validated agent configuration.

    Returns:
        Dictionary containing ``fetched_at``, ``location``, ``weather``,
        ``air_quality``, and ``news``.
    """
    location = fetch_location(config)
    lat = location["latitude"]
    lon = location["longitude"]

    weather = fetch_weather(lat, lon, config.timezone)
    air_quality = fetch_air_quality(lat, lon, config.timezone)
    news = fetch_all_news()

    fetched_at = datetime.now(get_timezone(config.timezone)).isoformat(timespec="seconds")
    return {
        "fetched_at": fetched_at,
        "location": location,
        "weather": weather,
        "air_quality": air_quality,
        "news": news,
    }
