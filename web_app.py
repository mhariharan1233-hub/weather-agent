"""Local Flask dashboard and background daily scheduler for the Weather & News Agent."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import schedule
from flask import Flask, flash, redirect, render_template, url_for

from config import BASE_DIR, AgentConfig, ConfigError, get_timezone, load_config
from main import compute_next_run_local
from modules.fetch_data import fetch_all_data
from modules.generate_content import generate_briefing
from orchestrator import run_once, setup_logging

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 600  # 10 minutes
HOST = "127.0.0.1"
PORT = 5000


def weather_code_to_emoji(code: Optional[int]) -> str:
    """Map a WMO weather code to a friendly weather emoji."""
    if code is None:
        return "🌡️"
    code_int = int(code)
    if code_int == 0:
        return "☀️"
    if code_int == 1:
        return "🌤️"
    if code_int == 2:
        return "⛅"
    if code_int == 3:
        return "☁️"
    if code_int in {45, 48}:
        return "🌫️"
    if code_int in {51, 53, 55, 56, 57}:
        return "🌦️"
    if code_int in {61, 63, 65, 66, 67, 80, 81, 82}:
        return "🌧️"
    if code_int in {71, 73, 75, 77, 85, 86}:
        return "❄️"
    if code_int in {95, 96, 99}:
        return "⛈️"
    return "🌡️"


def read_last_email_status(log_file: Path) -> str:
    """Inspect ``logs/agent.log`` for the latest email cycle outcome without leaking secrets."""
    if not log_file.exists():
        return "No email attempts recorded yet"

    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "Unable to read agent.log"

    for line in reversed(lines):
        timestamp = line[:19] if len(line) >= 19 else ""
        if "cycle completed successfully" in line or "Email sent successfully" in line:
            return f"Succeeded at {timestamp}"
        if "Step 3 aborted:" in line or "Gmail SMTP authentication failed" in line:
            return f"Failed at {timestamp} (SMTP authentication error — check Gmail App Password)"
        if "Step 3 (SMTP Trigger) failed" in line:
            return f"Failed at {timestamp} (SMTP delivery error)"
        if "Step 1 (Fetch Data) failed" in line:
            return f"Failed at {timestamp} (Data fetch error)"

    return "No email attempts recorded yet"


def _format_next_run(config: Optional[AgentConfig]) -> str:
    """Return a readable string for the next scheduled email run."""
    if config is None:
        return "Not scheduled (.env configuration required)"
    next_run = compute_next_run_local(config.send_time, config.timezone)
    return f"{next_run.strftime('%Y-%m-%d %H:%M:%S %Z')} (daily at {config.send_time} {config.timezone})"


def _start_background_scheduler(
    config: AgentConfig,
    state: dict[str, Any],
    state_lock: threading.Lock,
    stop_event: threading.Event,
) -> threading.Thread:
    """Start the daily scheduler loop in a daemon background thread."""
    local_scheduler = schedule.Scheduler()
    tz = get_timezone(config.timezone)
    use_schedule_tz = True

    def _scheduled_job() -> bool:
        ok = run_once(config=config)
        now_str = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
        with state_lock:
            state["last_email_status"] = (
                f"Succeeded at {now_str}" if ok else f"Failed at {now_str} (see logs/agent.log)"
            )
        return ok

    try:
        local_scheduler.every().day.at(config.send_time, config.timezone).do(_scheduled_job)
    except TypeError:
        use_schedule_tz = False

    def _loop() -> None:
        last_triggered_date: Optional[str] = None
        next_run = compute_next_run_local(config.send_time, config.timezone)
        logger.info(
            "Dashboard background scheduler started. Next run: %s",
            next_run.strftime("%Y-%m-%d %H:%M:%S %Z"),
        )
        while not stop_event.is_set():
            if use_schedule_tz:
                local_scheduler.run_pending()
            else:
                now_local = datetime.now(tz)
                today_key = now_local.strftime("%Y-%m-%d")
                if now_local.strftime("%H:%M") == config.send_time and last_triggered_date != today_key:
                    last_triggered_date = today_key
                    _scheduled_job()
            stop_event.wait(30)

    thread = threading.Thread(target=_loop, name="daily-email-scheduler", daemon=True)
    thread.start()
    return thread


def create_app(
    config: Optional[AgentConfig] = None,
    *,
    start_scheduler: bool = True,
    log_file: Optional[Path] = None,
) -> Flask:
    """Create and configure the Flask dashboard application.

    Args:
        config: Optional pre-loaded ``AgentConfig``. Loads from ``.env`` if omitted.
        start_scheduler: Whether to spawn the background daily scheduler thread.
        log_file: Optional path to ``agent.log`` for reading historical email status.

    Returns:
        Configured ``Flask`` application instance.
    """
    setup_logging()

    app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
    app.secret_key = os.urandom(24)

    resolved_config: Optional[AgentConfig] = config
    config_error: Optional[str] = None
    if resolved_config is None:
        try:
            resolved_config = load_config()
        except ConfigError as exc:
            config_error = str(exc)
            logger.warning("Dashboard started without valid .env configuration: %s", exc)

    resolved_log_file = log_file or (
        (resolved_config.base_dir if resolved_config else BASE_DIR) / "logs" / "agent.log"
    )

    state_lock = threading.Lock()
    state: dict[str, Any] = {
        "data": None,
        "briefing": None,
        "fetched_mono": None,
        "refreshed_at": None,
        "last_email_status": None,
    }

    stop_event = threading.Event()
    if start_scheduler and resolved_config is not None:
        _start_background_scheduler(resolved_config, state, state_lock, stop_event)

    def _get_cached_or_fetch(force_refresh: bool = False) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[str], Optional[str]]:
        if resolved_config is None:
            return None, None, None, None

        now_mono = time.monotonic()
        with state_lock:
            has_cache = (
                state["data"] is not None
                and state["briefing"] is not None
                and state["fetched_mono"] is not None
            )
            cache_valid = has_cache and (now_mono - state["fetched_mono"] < CACHE_TTL_SECONDS)
            if not force_refresh and cache_valid:
                return state["data"], state["briefing"], state["refreshed_at"], None

        try:
            data = fetch_all_data(resolved_config)
            briefing = generate_briefing(data, resolved_config)
            refreshed_at = datetime.now(get_timezone(resolved_config.timezone)).strftime(
                "%Y-%m-%d %H:%M:%S %Z"
            )
            with state_lock:
                state["data"] = data
                state["briefing"] = briefing
                state["fetched_mono"] = time.monotonic()
                state["refreshed_at"] = refreshed_at
            return data, briefing, refreshed_at, None
        except Exception as exc:
            logger.warning("Dashboard data refresh failed (%s).", type(exc).__name__)
            with state_lock:
                return (
                    state["data"],
                    state["briefing"],
                    state["refreshed_at"],
                    "Could not refresh live weather/news data. Check network connectivity and logs/agent.log.",
                )

    @app.get("/")
    def index() -> str:
        """Render the Weather & News dashboard home page."""
        data, briefing, refreshed_at, fetch_error = _get_cached_or_fetch(force_refresh=False)
        weather_code = data.get("weather", {}).get("weather_code") if data else None

        with state_lock:
            last_status = state["last_email_status"]
        if last_status is None:
            last_status = read_last_email_status(resolved_log_file)

        return render_template(
            "dashboard.html",
            config_ready=resolved_config is not None,
            config_error=config_error,
            fetch_error=fetch_error,
            data=data,
            briefing=briefing,
            refreshed_at=refreshed_at or "Never",
            weather_emoji=weather_code_to_emoji(weather_code),
            next_scheduled_run=_format_next_run(resolved_config),
            last_email_status=last_status,
        )

    @app.post("/refresh")
    def refresh():
        """Force-refresh weather, news, and briefing data without sending an email."""
        if resolved_config is None:
            flash("Cannot refresh: .env configuration is missing or incomplete.", "error")
            return redirect(url_for("index"))

        _, _, _, fetch_error = _get_cached_or_fetch(force_refresh=True)
        if fetch_error:
            flash(fetch_error, "error")
        else:
            flash("Weather, news, and briefing refreshed.", "success")
        return redirect(url_for("index"))

    @app.post("/send-email")
    def send_email_now():
        """Run the full orchestrator cycle immediately to send the briefing email."""
        if resolved_config is None:
            flash("Cannot send email: .env configuration is missing or incomplete.", "error")
            return redirect(url_for("index"))

        ok = run_once(config=resolved_config)
        now_str = datetime.now(get_timezone(resolved_config.timezone)).strftime(
            "%Y-%m-%d %H:%M:%S %Z"
        )
        with state_lock:
            state["last_email_status"] = (
                f"Succeeded at {now_str}" if ok else f"Failed at {now_str} (see logs/agent.log)"
            )

        if ok:
            flash("Daily briefing email sent successfully!", "success")
        else:
            flash("Email sending failed. Check logs/agent.log for details.", "error")
        return redirect(url_for("index"))

    app.extensions["weather_agent_stop_event"] = stop_event
    app.extensions["weather_agent_state"] = state
    return app


def main() -> None:
    """Start the localhost-only Flask dashboard and background daily scheduler."""
    app = create_app(start_scheduler=True)
    print(f"Starting Weather & News Dashboard on http://{HOST}:{PORT} (localhost only)")
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
