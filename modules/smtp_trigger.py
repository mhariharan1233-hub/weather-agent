"""Module 3: Render the HTML/plain-text email and send via Gmail SMTP (STARTTLS)."""

from __future__ import annotations

import html
import logging
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Optional

from config import AgentConfig

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 15


class EmailAuthError(RuntimeError):
    """Raised when Gmail SMTP authentication fails due to invalid credentials."""


def _fmt_value(value: Any, suffix: str = "", default: str = "N/A") -> str:
    """Format a metric value with an optional unit suffix."""
    if value is None:
        return default
    return f"{value}{suffix}"


def _fmt_clock(iso_timestamp: Optional[str]) -> str:
    """Extract HH:MM from an ISO-8601 timestamp string."""
    if not iso_timestamp:
        return "N/A"
    if "T" in iso_timestamp:
        return iso_timestamp.split("T", 1)[1][:5]
    return iso_timestamp


def _render_list_items(items: list[str]) -> str:
    """Render escaped HTML <li> elements from a list of strings."""
    if not items:
        return '<li style="margin-bottom:4px;">None</li>'
    return "\n".join(
        f'<li style="margin-bottom:6px;">{html.escape(str(item))}</li>'
        for item in items
    )


def _render_news_items(
    news_items: list[dict[str, Any]],
    summaries: list[str],
) -> str:
    """Render HTML list items for a news category with clickable headline links and summaries."""
    if not news_items and not summaries:
        return '<li style="margin-bottom:4px; color:#64748b;">No news available right now.</li>'

    if not news_items:
        return "\n".join(
            f'<li style="margin-bottom:8px;">{html.escape(str(summary))}</li>'
            for summary in summaries
        )

    rendered_items: list[str] = []
    for idx, item in enumerate(news_items):
        title = str(item.get("title") or "Untitled").strip()
        link = str(item.get("link") or "").strip()
        source = str(item.get("source") or "").strip()
        summary = str(summaries[idx]).strip() if idx < len(summaries) else ""

        title_esc = html.escape(title)
        source_html = (
            f' <span style="color:#64748b; font-size:12px;">({html.escape(source)})</span>'
            if source
            else ""
        )
        if link:
            link_esc = html.escape(link, quote=True)
            headline_html = (
                f'<a href="{link_esc}" style="color:#1d4ed8; font-weight:600; text-decoration:none;">'
                f"{title_esc}</a>{source_html}"
            )
        else:
            headline_html = f"<strong>{title_esc}</strong>{source_html}"

        if summary and summary != title:
            body_html = (
                f"{headline_html}<br/>"
                f'<span style="color:#334155;">{html.escape(summary)}</span>'
            )
        else:
            body_html = headline_html

        rendered_items.append(f'<li style="margin-bottom:10px;">{body_html}</li>')

    return "\n".join(rendered_items)


def build_subject(data: dict[str, Any]) -> str:
    """Build the email subject line in format 'Daily Briefing - {City} - {condition}, {temp}°C'."""
    location = data.get("location", {})
    weather = data.get("weather", {})
    city = location.get("city") or "Unknown City"
    condition = weather.get("condition") or "Weather Update"
    temp = weather.get("temperature_c")
    temp_str = f"{temp}" if temp is not None else "N/A"
    return f"Daily Briefing - {city} - {condition}, {temp_str}°C"


def _append_plain_news_section(
    lines: list[str],
    heading: str,
    news_items: list[dict[str, Any]],
    summaries: list[str],
) -> None:
    """Append a plain-text news subsection."""
    lines.append(f"  {heading}:")
    if not news_items and not summaries:
        lines.append("    * No news available right now.")
        return
    if not news_items:
        for summary in summaries:
            lines.append(f"    * {summary}")
        return
    for idx, item in enumerate(news_items):
        title = str(item.get("title") or "Untitled").strip()
        source = str(item.get("source") or "").strip()
        link = str(item.get("link") or "").strip()
        summary = str(summaries[idx]).strip() if idx < len(summaries) else ""
        header = f"{title} ({source})" if source else title
        lines.append(f"    * {header}")
        if summary and summary != title:
            lines.append(f"      {summary}")
        if link:
            lines.append(f"      {link}")


def render_plain_text(data: dict[str, Any], briefing: dict[str, Any]) -> str:
    """Render a clean plain-text version of the daily briefing email."""
    location = data.get("location", {})
    weather = data.get("weather", {})
    aqi = data.get("air_quality")
    news = data.get("news") or {}

    city = location.get("city", "Unknown")
    lines = [
        f"DAILY WEATHER & NEWS BRIEFING - {city}",
        f"Updated: {data.get('fetched_at', 'N/A')}",
        "",
        briefing.get("summary", ""),
        "",
        "WEATHER SNAPSHOT:",
        f"- Condition: {weather.get('condition', 'N/A')}",
        f"- Temperature: {_fmt_value(weather.get('temperature_c'), '°C')} (Feels like {_fmt_value(weather.get('feels_like_c'), '°C')})",
        f"- High / Low: {_fmt_value(weather.get('temp_max_c'), '°C')} / {_fmt_value(weather.get('temp_min_c'), '°C')}",
        f"- Rain Chance (12h): {_fmt_value(weather.get('max_rain_prob_12h_pct'), '%')} | Precip: {_fmt_value(weather.get('precipitation_mm'), ' mm')}",
        f"- Humidity: {_fmt_value(weather.get('humidity_pct'), '%')} | Wind: {_fmt_value(weather.get('wind_speed_kmh'), ' km/h')}",
        f"- UV Index (Now / Max): {_fmt_value(weather.get('uv_index'))} / {_fmt_value(weather.get('uv_index_max'))}",
        f"- Sunrise / Sunset: {_fmt_clock(weather.get('sunrise'))} / {_fmt_clock(weather.get('sunset'))}",
    ]

    if isinstance(aqi, dict):
        lines.append(
            f"- Air Quality: US AQI {aqi.get('us_aqi', 'N/A')} ({aqi.get('category', 'N/A')}), "
            f"PM2.5 {_fmt_value(aqi.get('pm2_5'), ' µg/m³')}"
        )
    else:
        lines.append("- Air Quality: Unavailable")

    lines.extend(["", "WHAT TO CARRY / WEAR:"])
    for item in briefing.get("carry_list", []):
        lines.append(f"  * {item}")

    lines.extend(["", "PRECAUTIONS & PREPARATION:"])
    for tip in briefing.get("precautions", []):
        lines.append(f"  * {tip}")

    lines.extend(["", "TOP NEWS:"])
    _append_plain_news_section(
        lines,
        "International",
        news.get("international") or [],
        briefing.get("international_news") or [],
    )
    _append_plain_news_section(
        lines,
        "India",
        news.get("india") or [],
        briefing.get("india_news") or [],
    )

    lines.extend(["", briefing.get("closing", "")])
    return "\n".join(lines)


def render_html_email(
    data: dict[str, Any],
    briefing: dict[str, Any],
    template_path: Optional[Path] = None,
) -> str:
    """Populate the HTML email template with escaped weather, news, and briefing data."""
    tpl_file = template_path or (
        Path(__file__).resolve().parent.parent / "templates" / "email_template.html"
    )
    html_template = tpl_file.read_text(encoding="utf-8")

    location = data.get("location", {})
    weather = data.get("weather", {})
    aqi = data.get("air_quality")
    news = data.get("news") or {}

    if isinstance(aqi, dict) and aqi.get("us_aqi") is not None:
        aqi_display = f"{aqi['us_aqi']} ({aqi.get('category', '')}) · PM2.5 {_fmt_value(aqi.get('pm2_5'), ' µg/m³')}"
    else:
        aqi_display = "Unavailable"

    uv_now = _fmt_value(weather.get("uv_index"))
    uv_max = _fmt_value(weather.get("uv_index_max"))

    replacements = {
        "{{SUBJECT}}": html.escape(build_subject(data)),
        "{{CITY}}": html.escape(str(location.get("city", "Unknown"))),
        "{{TEMP_C}}": html.escape(_fmt_value(weather.get("temperature_c"), "°C")),
        "{{CONDITION}}": html.escape(str(weather.get("condition", "N/A"))),
        "{{FEELS_LIKE_C}}": html.escape(_fmt_value(weather.get("feels_like_c"), "°C")),
        "{{DATE_DISPLAY}}": html.escape(str(data.get("fetched_at", "N/A")).replace("T", " ")),
        "{{SUMMARY}}": html.escape(str(briefing.get("summary", ""))),
        "{{TEMP_MAX_C}}": html.escape(_fmt_value(weather.get("temp_max_c"), "°C")),
        "{{TEMP_MIN_C}}": html.escape(_fmt_value(weather.get("temp_min_c"), "°C")),
        "{{RAIN_CHANCE}}": html.escape(_fmt_value(weather.get("max_rain_prob_12h_pct"), "%")),
        "{{PRECIP_MM}}": html.escape(_fmt_value(weather.get("precipitation_mm"), " mm")),
        "{{HUMIDITY}}": html.escape(_fmt_value(weather.get("humidity_pct"), "%")),
        "{{WIND_SPEED}}": html.escape(_fmt_value(weather.get("wind_speed_kmh"), " km/h")),
        "{{UV_INDEX}}": html.escape(f"{uv_now} / {uv_max}"),
        "{{AQI_DISPLAY}}": html.escape(aqi_display),
        "{{SUNRISE}}": html.escape(_fmt_clock(weather.get("sunrise"))),
        "{{SUNSET}}": html.escape(_fmt_clock(weather.get("sunset"))),
        "{{CARRY_LIST_HTML}}": _render_list_items(briefing.get("carry_list", [])),
        "{{PRECAUTIONS_HTML}}": _render_list_items(briefing.get("precautions", [])),
        "{{INTL_NEWS_HTML}}": _render_news_items(
            news.get("international") or [],
            briefing.get("international_news") or [],
        ),
        "{{INDIA_NEWS_HTML}}": _render_news_items(
            news.get("india") or [],
            briefing.get("india_news") or [],
        ),
        "{{CLOSING}}": html.escape(str(briefing.get("closing", ""))),
        "{{LOCATION_SOURCE}}": html.escape(str(location.get("source", "unknown"))),
        "{{BRIEFING_SOURCE}}": html.escape(str(briefing.get("source", "gemini"))),
    }

    rendered = html_template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


def build_mime_message(
    data: dict[str, Any],
    briefing: dict[str, Any],
    config: AgentConfig,
) -> MIMEMultipart:
    """Build a multipart/alternative MIME message containing plain text and HTML parts."""
    subject = build_subject(data)
    template_path = config.base_dir / "templates" / "email_template.html"

    plain_body = render_plain_text(data, briefing)
    html_body = render_html_email(data, briefing, template_path=template_path)

    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = config.email_from
    message["To"] = config.email_to

    message.attach(MIMEText(plain_body, "plain", "utf-8"))
    message.attach(MIMEText(html_body, "html", "utf-8"))
    return message


def send_briefing_email(
    data: dict[str, Any],
    briefing: dict[str, Any],
    config: AgentConfig,
) -> None:
    """Send the daily weather & news HTML email via SMTP STARTTLS.

    Args:
        data: Combined fetched payload.
        briefing: Generated briefing dictionary.
        config: Validated agent configuration.

    Raises:
        EmailAuthError: When SMTP login fails (e.g., invalid Gmail App Password).
        smtplib.SMTPException: On other SMTP transport errors.
    """
    message = build_mime_message(data, briefing, config)
    ssl_context = ssl.create_default_context()

    try:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            server.starttls(context=ssl_context)
            server.ehlo()
            server.login(config.smtp_user, config.smtp_password)
            server.sendmail(config.email_from, [config.email_to], message.as_string())
        logger.info("Email sent successfully to %s (Subject: %s)", config.email_to, message["Subject"])
    except smtplib.SMTPAuthenticationError as exc:
        logger.error(
            "Gmail SMTP authentication failed. Please verify SMTP_USER and regenerate your "
            "16-character Gmail App Password in your Google Account Security settings, then "
            "update SMTP_PASSWORD in .env."
        )
        raise EmailAuthError(
            "SMTP authentication failed. Regenerate your Gmail App Password and update SMTP_PASSWORD in .env."
        ) from exc
