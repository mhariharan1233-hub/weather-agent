"""Configuration loader and validator for the Daily Weather & News Email Agent."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytz
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = BASE_DIR / ".env"

_TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

DEFAULT_FALLBACK_LAT = 11.0168
DEFAULT_FALLBACK_LON = 76.9558
DEFAULT_FALLBACK_CITY = "Coimbatore"

# RSS news feed URLs (free, no API key required)
INTL_NEWS_FEED_URL = "https://feeds.bbci.co.uk/news/world/rss.xml"
INTL_NEWS_FALLBACK_URL = "https://feeds.bbci.co.uk/news/rss.xml"
INDIA_NEWS_FEED_URL = "https://www.thehindu.com/news/national/feeder/default.rss"
INDIA_NEWS_FALLBACK_URL = "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms"


class ConfigError(ValueError):
    """Raised when required configuration values are missing or invalid."""


def get_timezone(timezone_name: str) -> tzinfo:
    """Resolve an IANA timezone name via ZoneInfo, falling back to pytz on Windows."""
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        try:
            return pytz.timezone(timezone_name)
        except pytz.UnknownTimeZoneError as exc:
            raise ConfigError(
                f"'TIMEZONE' is not a recognized IANA timezone: {timezone_name!r}"
            ) from exc


@dataclass(frozen=True)
class AgentConfig:
    """Validated runtime configuration for the weather and news agent."""

    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    email_from: str
    email_to: str
    gemini_api_key: str
    gemini_model: str
    fallback_lat: float
    fallback_lon: float
    fallback_city: str
    send_time: str
    timezone: str
    base_dir: Path = BASE_DIR
    use_fallback_location: bool = True


def _is_placeholder(value: Optional[str]) -> bool:
    """Return True if a value looks empty or like an unfilled template placeholder."""
    if value is None:
        return True
    stripped = value.strip()
    if not stripped:
        return True
    return stripped.startswith("<") and stripped.endswith(">")


def _require_str(env: dict[str, Optional[str]], key: str) -> str:
    """Read a required non-placeholder string from environment variables."""
    value = env.get(key)
    if _is_placeholder(value):
        raise ConfigError(
            f"Missing or placeholder value for '{key}' in environment or .env. "
            f"Please set a real value for {key}."
        )
    return value.strip()  # type: ignore[union-attr]


def _parse_int(value: str, key: str) -> int:
    """Parse an integer configuration value with a clear error message."""
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"'{key}' must be a valid integer, got: {value!r}") from exc


def _parse_float(value: str, key: str) -> float:
    """Parse a float configuration value with a clear error message."""
    try:
        return float(value)
    except ValueError as exc:
        raise ConfigError(f"'{key}' must be a valid decimal number, got: {value!r}") from exc


def _optional_str(env: dict[str, Optional[str]], key: str) -> Optional[str]:
    """Read an optional string, returning None if empty or a placeholder."""
    value = env.get(key)
    if _is_placeholder(value):
        return None
    return value.strip()  # type: ignore[union-attr]


def _optional_float(env: dict[str, Optional[str]], key: str) -> Optional[float]:
    """Read an optional float, returning None if empty or a placeholder."""
    raw = _optional_str(env, key)
    if raw is None:
        return None
    return _parse_float(raw, key)


def _parse_bool(env: dict[str, Optional[str]], key: str, default: bool = True) -> bool:
    """Read an optional boolean ('true', '1', 'yes' -> True), returning default if unset."""
    raw = _optional_str(env, key)
    if raw is None:
        return default
    return raw.lower() in {"true", "1", "yes"}


def load_config(env_path: Optional[Path] = None) -> AgentConfig:
    """Load and validate configuration from environment variables and optional .env file.

    Args:
        env_path: Optional explicit path to a .env file. Defaults to
            ``weather_agent/.env``. Loaded only if the file exists.

    Returns:
        A validated ``AgentConfig`` instance.

    Raises:
        ConfigError: If any required setting is missing or malformed.
    """
    target_env = env_path or DEFAULT_ENV_PATH
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    env: dict[str, Optional[str]] = dict(os.environ)

    smtp_host = _optional_str(env, "SMTP_HOST") or "smtp.gmail.com"
    smtp_port = _parse_int(_optional_str(env, "SMTP_PORT") or "587", "SMTP_PORT")
    smtp_user = _require_str(env, "SMTP_USER")
    smtp_password = _require_str(env, "SMTP_PASSWORD")
    email_from = _require_str(env, "EMAIL_FROM")
    email_to = _require_str(env, "EMAIL_TO")

    gemini_api_key = _require_str(env, "GEMINI_API_KEY")
    gemini_model = _optional_str(env, "GEMINI_MODEL") or "gemini-2.5-flash"

    fallback_lat_raw = _optional_float(env, "FALLBACK_LAT")
    fallback_lat = fallback_lat_raw if fallback_lat_raw is not None else DEFAULT_FALLBACK_LAT
    fallback_lon_raw = _optional_float(env, "FALLBACK_LON")
    fallback_lon = fallback_lon_raw if fallback_lon_raw is not None else DEFAULT_FALLBACK_LON
    fallback_city = _optional_str(env, "FALLBACK_CITY") or DEFAULT_FALLBACK_CITY
    use_fallback_location = _parse_bool(env, "USE_FALLBACK_LOCATION", default=True)

    send_time = _optional_str(env, "SEND_TIME") or "15:58"
    if not _TIME_PATTERN.match(send_time):
        raise ConfigError(
            f"'SEND_TIME' must be in 24-hour HH:MM format (e.g. 15:58), got: {send_time!r}"
        )

    timezone = _optional_str(env, "TIMEZONE") or "Asia/Kolkata"
    get_timezone(timezone)

    return AgentConfig(
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=smtp_password,
        email_from=email_from,
        email_to=email_to,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        fallback_lat=fallback_lat,
        fallback_lon=fallback_lon,
        fallback_city=fallback_city,
        send_time=send_time,
        timezone=timezone,
        base_dir=BASE_DIR,
        use_fallback_location=use_fallback_location,
    )
