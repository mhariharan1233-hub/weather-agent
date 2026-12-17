"""Orchestrator: coordinates fetch -> generate -> send with retries and logging."""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Callable, Optional, TypeVar

from config import BASE_DIR, AgentConfig, ConfigError, load_config
from modules.fetch_data import fetch_all_data
from modules.generate_content import build_fallback_briefing, generate_briefing
from modules.smtp_trigger import EmailAuthError, send_briefing_email

logger = logging.getLogger(__name__)

T = TypeVar("T")


def setup_logging(log_dir: Optional[Path] = None) -> logging.Logger:
    """Configure console and file logging (``logs/agent.log``) without duplicate handlers.

    Args:
        log_dir: Optional directory for ``agent.log``. Defaults to ``weather_agent/logs``.

    Returns:
        Configured root logger.
    """
    target_dir = log_dir or (BASE_DIR / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "agent.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    if root_logger.handlers:
        return root_logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)
    return root_logger


def _run_with_retries(
    step_name: str,
    func: Callable[[], T],
    *,
    max_retries: int = 3,
    backoff_seconds: float = 5.0,
    non_retryable: tuple[type[BaseException], ...] = (),
) -> T:
    """Execute ``func`` with up to ``max_retries`` retries and fixed backoff.

    Args:
        step_name: Human-readable label for log output.
        func: Zero-argument callable to execute.
        max_retries: Maximum retry attempts after the initial try.
        backoff_seconds: Delay in seconds between attempts.
        non_retryable: Exception types that should fail immediately without retrying.

    Returns:
        The return value of ``func``.
    """
    total_attempts = max_retries + 1
    last_exc: Optional[BaseException] = None

    for attempt in range(1, total_attempts + 1):
        try:
            logger.info("[%s] Starting attempt %d/%d...", step_name, attempt, total_attempts)
            result = func()
            logger.info("[%s] Completed successfully.", step_name)
            return result
        except non_retryable:
            raise
        except Exception as exc:
            last_exc = exc
            logger.warning("[%s] Attempt %d/%d failed: %s", step_name, attempt, total_attempts, exc)
            if attempt < total_attempts and backoff_seconds > 0:
                logger.info("[%s] Retrying in %.1f seconds...", step_name, backoff_seconds)
                time.sleep(backoff_seconds)

    assert last_exc is not None
    raise last_exc


def run_once(
    config: Optional[AgentConfig] = None,
    *,
    backoff_seconds: float = 5.0,
) -> bool:
    """Run one complete cycle: Fetch Data -> Generate Content -> Send Email.

    Args:
        config: Optional pre-loaded ``AgentConfig``. Loads from ``.env`` if omitted.
        backoff_seconds: Retry delay in seconds (overridable for fast tests).

    Returns:
        ``True`` if the briefing email was sent, ``False`` if a fatal error occurred.
    """
    setup_logging()
    logger.info("=== Daily Weather & News Agent cycle started ===")

    try:
        cfg = config or load_config()
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return False

    # Step 1: Fetch Data
    try:
        data = _run_with_retries(
            "Step 1: Fetch Data",
            lambda: fetch_all_data(cfg),
            max_retries=3,
            backoff_seconds=backoff_seconds,
        )
    except Exception as exc:
        logger.error("Step 1 (Fetch Data) failed after retries: %s", exc)
        return False

    # Step 2: Generate Content (always falls back to rule-based briefing if Gemini fails)
    try:
        briefing = _run_with_retries(
            "Step 2: Generate Content",
            lambda: generate_briefing(data, cfg, raise_on_error=True),
            max_retries=3,
            backoff_seconds=backoff_seconds,
        )
    except Exception as exc:
        logger.warning(
            "Step 2 (Gemini) failed after retries (%s); using rule-based fallback briefing.",
            exc,
        )
        briefing = build_fallback_briefing(data)

    # Step 3: Send Email via SMTP
    try:
        _run_with_retries(
            "Step 3: SMTP Trigger",
            lambda: send_briefing_email(data, briefing, cfg),
            max_retries=3,
            backoff_seconds=backoff_seconds,
            non_retryable=(EmailAuthError,),
        )
    except EmailAuthError as exc:
        logger.error("Step 3 aborted: %s", exc)
        return False
    except Exception as exc:
        logger.error("Step 3 (SMTP Trigger) failed after retries: %s", exc)
        return False

    logger.info("=== Daily Weather & News Agent cycle completed successfully ===")
    return True
