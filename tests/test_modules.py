"""Unit tests for config, fetch_data, fetch_news, generate_content, smtp_trigger, orchestrator, and web_app."""

from __future__ import annotations

import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from config import BASE_DIR, AgentConfig, ConfigError, get_timezone, load_config
from main import main as cli_main
from modules.fetch_data import (
    fetch_all_data,
    fetch_location,
    weather_code_to_text,
)
from modules.fetch_news import fetch_all_news
from modules.generate_content import (
    REQUIRED_KEYS,
    build_fallback_briefing,
    generate_briefing,
    parse_briefing_json,
)
from modules.smtp_trigger import (
    EmailAuthError,
    build_mime_message,
    build_subject,
    send_briefing_email,
)
from orchestrator import run_once
from web_app import HOST, PORT, create_app, read_last_email_status, weather_code_to_emoji


def _sample_config(**overrides) -> AgentConfig:
    """Create a valid in-memory AgentConfig for tests."""
    defaults = dict(
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sender@example.com",
        smtp_password="test-app-password",
        email_from="sender@example.com",
        email_to="recipient@example.com",
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-2.5-flash",
        fallback_lat=11.0168,
        fallback_lon=76.9558,
        fallback_city="Coimbatore",
        send_time="15:58",
        timezone="Asia/Kolkata",
        base_dir=BASE_DIR,
        use_fallback_location=True,
    )
    defaults.update(overrides)
    return AgentConfig(**defaults)


def _mock_response(json_data: dict, status_code: int = 200) -> MagicMock:
    """Create a mock requests.Response object for JSON APIs."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.raise_for_status.return_value = None
    return resp


def _mock_rss_response(xml_text: str, status_code: int = 200) -> MagicMock:
    """Create a mock requests.Response object for RSS XML feeds."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = xml_text
    resp.raise_for_status.return_value = None
    return resp


SAMPLE_INTL_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>BBC News - World</title>
    <item>
      <title>Global Climate Summit Opens</title>
      <description>&lt;p&gt;Leaders gather to discuss &lt;b&gt;renewable energy&lt;/b&gt; targets.&lt;/p&gt;</description>
      <link>https://www.bbc.com/news/world-1</link>
    </item>
    <item>
      <title>New Ocean Mapping Mission</title>
      <description>Researchers launch autonomous vessels to map deep-sea trenches.</description>
      <link>https://www.bbc.com/news/world-2</link>
    </item>
    <item>
      <title>Third Item Should Be Ignored</title>
      <description>Extra item beyond top 2.</description>
      <link>https://www.bbc.com/news/world-3</link>
    </item>
  </channel>
</rss>"""

SAMPLE_INDIA_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>The Hindu - National</title>
    <item>
      <title>ISRO Announces Next Mission</title>
      <description>&lt;div&gt;New satellite launch scheduled for next quarter.&lt;/div&gt;</description>
      <link>https://www.thehindu.com/news/national/1</link>
    </item>
    <item>
      <title>Monsoon Forecast Updated</title>
      <description>Meteorological department issues updated rainfall outlook.</description>
      <link>https://www.thehindu.com/news/national/2</link>
    </item>
  </channel>
</rss>"""


class TestConfig(unittest.TestCase):
    """Tests for .env and environment variable loading and validation."""

    def test_load_valid_env(self) -> None:
        env_content = "\n".join(
            [
                "SMTP_HOST=smtp.gmail.com",
                "SMTP_PORT=587",
                "SMTP_USER=user@gmail.com",
                "SMTP_PASSWORD=abcdabcdabcdabcd",
                "EMAIL_FROM=user@gmail.com",
                "EMAIL_TO=user@gmail.com",
                "GEMINI_API_KEY=AIzaTestKey",
                "GEMINI_MODEL=gemini-2.5-flash",
                "FALLBACK_LAT=11.0168",
                "FALLBACK_LON=76.9558",
                "FALLBACK_CITY=Coimbatore",
                "SEND_TIME=15:58",
                "TIMEZONE=Asia/Kolkata",
            ]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(env_content, encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True):
                cfg = load_config(env_path=env_file)

        self.assertEqual(cfg.smtp_port, 587)
        self.assertEqual(cfg.fallback_city, "Coimbatore")
        self.assertTrue(cfg.use_fallback_location)

    def test_load_from_env_vars_without_dotenv_file(self) -> None:
        env_vars = {
            "SMTP_USER": "actions@gmail.com",
            "SMTP_PASSWORD": "abcdabcdabcdabcd",
            "EMAIL_FROM": "actions@gmail.com",
            "EMAIL_TO": "recipient@gmail.com",
            "GEMINI_API_KEY": "AIzaActionsKey",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_env = Path(tmpdir) / ".env.missing"
            with patch.dict("os.environ", env_vars, clear=True):
                cfg = load_config(env_path=missing_env)

        self.assertEqual(cfg.smtp_host, "smtp.gmail.com")
        self.assertEqual(cfg.smtp_port, 587)
        self.assertEqual(cfg.fallback_city, "Coimbatore")
        self.assertTrue(cfg.use_fallback_location)

    def test_use_fallback_location_boolean_parsing(self) -> None:
        base_lines = [
            "SMTP_HOST=smtp.gmail.com",
            "SMTP_PORT=587",
            "SMTP_USER=user@gmail.com",
            "SMTP_PASSWORD=abcdabcdabcdabcd",
            "EMAIL_FROM=user@gmail.com",
            "EMAIL_TO=user@gmail.com",
            "GEMINI_API_KEY=AIzaTestKey",
            "FALLBACK_LAT=11.0168",
            "FALLBACK_LON=76.9558",
            "FALLBACK_CITY=Coimbatore",
        ]
        for truthy in ("true", "TRUE", "1", "yes", "Yes"):
            with tempfile.TemporaryDirectory() as tmpdir:
                env_file = Path(tmpdir) / ".env"
                env_file.write_text(
                    "\n".join(base_lines + [f"USE_FALLBACK_LOCATION={truthy}"]),
                    encoding="utf-8",
                )
                with patch.dict("os.environ", {}, clear=True):
                    cfg = load_config(env_path=env_file)
                self.assertTrue(cfg.use_fallback_location, f"Failed for {truthy!r}")

        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "\n".join(base_lines + ["USE_FALLBACK_LOCATION=false"]),
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                cfg = load_config(env_path=env_file)
            self.assertFalse(cfg.use_fallback_location)

    def test_placeholder_password_raises_config_error(self) -> None:
        env_content = "\n".join(
            [
                "SMTP_HOST=smtp.gmail.com",
                "SMTP_PORT=587",
                "SMTP_USER=user@gmail.com",
                "SMTP_PASSWORD=<my Gmail App Password>",
                "EMAIL_FROM=user@gmail.com",
                "EMAIL_TO=user@gmail.com",
                "GEMINI_API_KEY=AIzaTestKey",
            ]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(env_content, encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaises(ConfigError):
                    load_config(env_path=env_file)


class TestFetchNews(unittest.TestCase):
    """Tests for Module 1b (fetch_news.py)."""

    @patch("modules.fetch_news.requests.get")
    def test_fetch_all_news_normal_case(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = [
            _mock_rss_response(SAMPLE_INTL_RSS),
            _mock_rss_response(SAMPLE_INDIA_RSS),
        ]

        news = fetch_all_news()

        self.assertEqual(len(news["international"]), 2)
        self.assertEqual(len(news["india"]), 2)
        self.assertEqual(news["international"][0]["title"], "Global Climate Summit Opens")
        self.assertEqual(
            news["international"][0]["description"],
            "Leaders gather to discuss renewable energy targets.",
        )
        self.assertEqual(news["international"][0]["source"], "BBC News - World")
        self.assertEqual(news["india"][0]["title"], "ISRO Announces Next Mission")
        self.assertEqual(news["india"][0]["description"], "New satellite launch scheduled for next quarter.")

    @patch("modules.fetch_news.requests.get")
    def test_fetch_all_news_one_feed_fails_uses_fallback(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = [
            requests.Timeout("primary intl feed timed out"),
            _mock_rss_response(SAMPLE_INTL_RSS),
            _mock_rss_response(SAMPLE_INDIA_RSS),
        ]

        news = fetch_all_news()

        self.assertEqual(len(news["international"]), 2)
        self.assertEqual(len(news["india"]), 2)
        self.assertEqual(mock_get.call_count, 3)

    @patch("modules.fetch_news.requests.get")
    def test_fetch_all_news_both_feeds_fail_returns_empty_list(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = requests.ConnectionError("network down")

        news = fetch_all_news()

        self.assertEqual(news["international"], [])
        self.assertEqual(news["india"], [])
        self.assertEqual(mock_get.call_count, 4)


class TestFetchData(unittest.TestCase):
    """Tests for Module 1 (fetch_data.py)."""

    def test_weather_code_text(self) -> None:
        self.assertEqual(weather_code_to_text(95), "Thunderstorm")
        self.assertEqual(weather_code_to_text(0), "Clear sky")

    @patch("modules.fetch_data.requests.get")
    def test_fetch_all_data_happy_path(self, mock_get: MagicMock) -> None:
        cfg = _sample_config()

        midnight = datetime.now(get_timezone(cfg.timezone)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        hourly_times = [(midnight + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(48)]

        weather_payload = {
            "current": {
                "temperature_2m": 28.4,
                "apparent_temperature": 30.1,
                "relative_humidity_2m": 65,
                "precipitation": 0.0,
                "weather_code": 2,
                "wind_speed_10m": 12.5,
                "uv_index": 5.2,
            },
            "hourly": {
                "time": hourly_times,
                "precipitation_probability": [20] * 12 + [45] * 36,
                "temperature_2m": [27.0] * 48,
            },
            "daily": {
                "temperature_2m_max": [30.5],
                "temperature_2m_min": [19.2],
                "precipitation_sum": [1.4],
                "sunrise": ["2026-12-16T06:34"],
                "sunset": ["2026-12-16T17:55"],
                "uv_index_max": [7.5],
            },
        }
        aqi_payload = {"current": {"us_aqi": 72, "pm2_5": 18.4}}

        mock_get.side_effect = [
            _mock_response(weather_payload),
            _mock_response(aqi_payload),
            _mock_rss_response(SAMPLE_INTL_RSS),
            _mock_rss_response(SAMPLE_INDIA_RSS),
        ]

        result = fetch_all_data(cfg)

        self.assertEqual(result["location"]["city"], "Coimbatore")
        self.assertEqual(result["location"]["source"], "fallback")
        self.assertEqual(result["weather"]["condition"], "Partly cloudy")
        self.assertEqual(result["weather"]["temperature_c"], 28.4)
        self.assertEqual(len(result["weather"]["next_12h"]), 12)
        self.assertEqual(result["air_quality"]["us_aqi"], 72)
        self.assertEqual(result["air_quality"]["category"], "Moderate")
        self.assertEqual(len(result["news"]["international"]), 2)
        self.assertEqual(len(result["news"]["india"]), 2)
        self.assertNotIn("traffic", result)

    @patch("modules.fetch_data.requests.get")
    def test_fetch_location_always_uses_configured_fallback_without_ip_lookup(
        self, mock_get: MagicMock
    ) -> None:
        cfg = _sample_config()
        location = fetch_location(cfg)

        mock_get.assert_not_called()
        self.assertEqual(location["latitude"], 11.0168)
        self.assertEqual(location["longitude"], 76.9558)
        self.assertEqual(location["city"], "Coimbatore")
        self.assertEqual(location["source"], "fallback")


class TestGenerateContent(unittest.TestCase):
    """Tests for Module 2 (generate_content.py)."""

    def _sample_data(self) -> dict:
        return {
            "fetched_at": "2026-12-16T15:58:00+05:30",
            "location": {"latitude": 11.0168, "longitude": 76.9558, "city": "Coimbatore", "source": "fallback"},
            "weather": {
                "temperature_c": 26.5,
                "feels_like_c": 27.0,
                "humidity_pct": 78,
                "precipitation_mm": 2.4,
                "weather_code": 61,
                "condition": "Slight rain",
                "wind_speed_kmh": 14.0,
                "uv_index": 3.0,
                "temp_max_c": 28.0,
                "temp_min_c": 19.0,
                "precipitation_sum_mm": 6.0,
                "sunrise": "2026-12-16T06:34",
                "sunset": "2026-12-16T17:55",
                "uv_index_max": 6.0,
                "max_rain_prob_12h_pct": 80,
                "next_12h": [],
            },
            "air_quality": {"us_aqi": 45, "pm2_5": 11.2, "category": "Good"},
            "news": {
                "international": [
                    {
                        "title": "Global Climate Summit Opens",
                        "description": "Leaders gather to discuss renewable energy targets.",
                        "link": "https://www.bbc.com/news/world-1",
                        "source": "BBC News",
                    }
                ],
                "india": [
                    {
                        "title": "ISRO Announces Next Mission",
                        "description": "New satellite launch scheduled for next quarter.",
                        "link": "https://www.thehindu.com/news/national/1",
                        "source": "The Hindu",
                    }
                ],
            },
        }

    def test_parse_briefing_json_strips_code_fences(self) -> None:
        raw = """```json
        {
          "summary": "Light rain in Coimbatore at 26.5°C.",
          "carry_list": ["Umbrella", "Waterproof pouch"],
          "precautions": ["Avoid waterlogged areas.", "Keep phone charged."],
          "international_news": ["World leaders met at the climate summit to discuss renewable energy targets."],
          "india_news": ["ISRO scheduled a new satellite launch for the next quarter."],
          "closing": "Stay dry and have a great day!"
        }
        ```"""
        parsed = parse_briefing_json(raw)
        for key in REQUIRED_KEYS:
            self.assertIn(key, parsed)
        self.assertEqual(parsed["source"], "gemini")

    @patch("modules.generate_content.genai.Client")
    def test_generate_briefing_uses_fallback_when_gemini_fails(self, mock_client_cls: MagicMock) -> None:
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = RuntimeError("API down")
        mock_client_cls.return_value = mock_client

        briefing = generate_briefing(self._sample_data(), _sample_config())

        self.assertEqual(briefing["source"], "fallback")
        for key in REQUIRED_KEYS:
            self.assertIn(key, briefing)
        self.assertTrue(any("Umbrella" in item for item in briefing["carry_list"]))
        self.assertEqual(briefing["international_news"], ["Global Climate Summit Opens"])
        self.assertEqual(briefing["india_news"], ["ISRO Announces Next Mission"])

    def test_fallback_briefing_handles_empty_news(self) -> None:
        data = self._sample_data()
        data["news"] = {"international": [], "india": []}
        briefing = build_fallback_briefing(data)
        self.assertEqual(briefing["international_news"], [])
        self.assertEqual(briefing["india_news"], [])


class TestSmtpTrigger(unittest.TestCase):
    """Tests for Module 3 (smtp_trigger.py)."""

    def _sample_payload(self) -> tuple[dict, dict]:
        data = {
            "fetched_at": "2026-12-16T15:58:00+05:30",
            "location": {"city": "Coimbatore", "source": "fallback"},
            "weather": {
                "temperature_c": 27.0,
                "feels_like_c": 28.0,
                "humidity_pct": 60,
                "precipitation_mm": 0.0,
                "weather_code": 1,
                "condition": "Mainly clear",
                "wind_speed_kmh": 10.0,
                "uv_index": 4.0,
                "temp_max_c": 29.0,
                "temp_min_c": 18.0,
                "sunrise": "2026-12-16T06:34",
                "sunset": "2026-12-16T17:55",
                "uv_index_max": 7.0,
                "max_rain_prob_12h_pct": 10,
            },
            "air_quality": {"us_aqi": 55, "pm2_5": 14.2, "category": "Moderate"},
            "news": {
                "international": [
                    {
                        "title": "Global Climate Summit Opens",
                        "description": "Leaders gather to discuss renewable energy targets.",
                        "link": "https://www.bbc.com/news/world-1",
                        "source": "BBC News",
                    }
                ],
                "india": [
                    {
                        "title": "ISRO Announces Next Mission",
                        "description": "New satellite launch scheduled for next quarter.",
                        "link": "https://www.thehindu.com/news/national/1",
                        "source": "The Hindu",
                    }
                ],
            },
        }
        briefing = {
            "summary": "Mainly clear skies in Coimbatore at 27.0°C.",
            "carry_list": ["Water bottle", "Sunglasses"],
            "precautions": ["Enjoy a pleasant afternoon."],
            "international_news": ["Leaders met at the climate summit to discuss renewable energy."],
            "india_news": ["ISRO scheduled a new satellite launch for next quarter."],
            "closing": "Have a great day!",
            "source": "gemini",
        }
        return data, briefing

    def test_subject_and_mime_rendering(self) -> None:
        data, briefing = self._sample_payload()
        cfg = _sample_config()

        subject = build_subject(data)
        self.assertEqual(subject, "Daily Briefing - Coimbatore - Mainly clear, 27.0°C")

        msg = build_mime_message(data, briefing, cfg)
        self.assertEqual(msg["Subject"], subject)
        parts = msg.get_payload()
        self.assertEqual(len(parts), 2)
        html_part = parts[1].get_payload(decode=True).decode("utf-8")
        self.assertIn("Top News", html_part)
        self.assertIn("Global Climate Summit Opens", html_part)
        self.assertIn("https://www.bbc.com/news/world-1", html_part)
        self.assertIn("ISRO Announces Next Mission", html_part)
        self.assertIn("Coimbatore", html_part)
        self.assertNotIn("Traffic", html_part)

    @patch("modules.smtp_trigger.smtplib.SMTP")
    def test_send_briefing_email_success_and_auth_error(self, mock_smtp_cls: MagicMock) -> None:
        data, briefing = self._sample_payload()
        cfg = _sample_config()

        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        send_briefing_email(data, briefing, cfg)
        mock_server.starttls.assert_called_once()
        mock_server.login.assert_called_once_with(cfg.smtp_user, cfg.smtp_password)
        mock_server.sendmail.assert_called_once()

        mock_server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
        with self.assertRaises(EmailAuthError):
            send_briefing_email(data, briefing, cfg)


class TestOrchestratorAndCli(unittest.TestCase):
    """Tests for orchestrator.run_once and main.py --now exit codes."""

    @patch("orchestrator.send_briefing_email")
    @patch("orchestrator.generate_briefing")
    @patch("orchestrator.fetch_all_data")
    def test_run_once_retries_fetch_and_falls_back_on_gemini_failure(
        self,
        mock_fetch: MagicMock,
        mock_generate: MagicMock,
        mock_send: MagicMock,
    ) -> None:
        cfg = _sample_config()
        sample_data = {
            "fetched_at": "2026-12-16T15:58:00+05:30",
            "location": {"city": "Coimbatore", "source": "fallback"},
            "weather": {"condition": "Clear sky", "temperature_c": 26.0, "weather_code": 0},
            "air_quality": None,
            "news": {"international": [], "india": []},
        }
        mock_fetch.side_effect = [RuntimeError("temporary glitch"), sample_data]
        mock_generate.side_effect = RuntimeError("Gemini outage")

        ok = run_once(config=cfg, backoff_seconds=0)

        self.assertTrue(ok)
        self.assertEqual(mock_fetch.call_count, 2)
        mock_send.assert_called_once()
        sent_briefing = mock_send.call_args[0][1]
        self.assertEqual(sent_briefing["source"], "fallback")

    @patch("main.run_once", return_value=True)
    @patch("main.load_config")
    def test_cli_now_returns_zero_on_success(
        self,
        mock_load: MagicMock,
        mock_run_once: MagicMock,
    ) -> None:
        mock_load.return_value = _sample_config()
        code = cli_main(["--now"])
        self.assertEqual(code, 0)
        mock_run_once.assert_called_once()

    @patch("main.run_once", return_value=False)
    @patch("main.load_config")
    def test_cli_now_returns_one_on_failure(
        self,
        mock_load: MagicMock,
        mock_run_once: MagicMock,
    ) -> None:
        mock_load.return_value = _sample_config()
        code = cli_main(["--now"])
        self.assertEqual(code, 1)
        mock_run_once.assert_called_once()


class TestWebApp(unittest.TestCase):
    """Tests for the Flask dashboard in web_app.py."""

    def _sample_data(self) -> dict:
        return {
            "fetched_at": "2026-12-16T15:40:00+05:30",
            "location": {"latitude": 11.0168, "longitude": 76.9558, "city": "Coimbatore", "source": "fallback"},
            "weather": {
                "temperature_c": 27.5,
                "feels_like_c": 28.0,
                "humidity_pct": 62,
                "precipitation_mm": 0.0,
                "weather_code": 1,
                "condition": "Mainly clear",
                "wind_speed_kmh": 11.2,
                "uv_index": 4.5,
                "temp_max_c": 29.0,
                "temp_min_c": 18.5,
                "max_rain_prob_12h_pct": 15,
            },
            "air_quality": {"us_aqi": 64, "pm2_5": 16.0, "category": "Moderate"},
            "news": {
                "international": [
                    {
                        "title": "Global Climate Summit Opens",
                        "description": "Leaders gather to discuss renewable energy targets.",
                        "link": "https://www.bbc.com/news/world-1",
                        "source": "BBC News",
                    }
                ],
                "india": [],
            },
        }

    def _sample_briefing(self) -> dict:
        return {
            "summary": "Mainly clear skies in Coimbatore at 27.5°C.",
            "carry_list": ["Water bottle", "Sunglasses"],
            "precautions": ["Stay hydrated during afternoon travel."],
            "international_news": ["World leaders met at the climate summit."],
            "india_news": [],
            "closing": "Have a great day!",
            "source": "gemini",
        }

    def test_localhost_binding_and_emoji_mapping(self) -> None:
        self.assertEqual(HOST, "127.0.0.1")
        self.assertEqual(PORT, 5000)
        self.assertEqual(weather_code_to_emoji(0), "☀️")
        self.assertEqual(weather_code_to_emoji(95), "⛈️")

    @patch("web_app.generate_briefing")
    @patch("web_app.fetch_all_data")
    def test_dashboard_home_caches_and_hides_secrets(
        self,
        mock_fetch: MagicMock,
        mock_generate: MagicMock,
    ) -> None:
        cfg = _sample_config(
            smtp_password="SUPER_SECRET_SMTP_PASS",
            gemini_api_key="SUPER_SECRET_GEMINI_KEY",
        )
        mock_fetch.return_value = self._sample_data()
        mock_generate.return_value = self._sample_briefing()

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "agent.log"
            log_file.write_text(
                "2026-12-16 15:00:00 | INFO     | orchestrator | === Daily Weather & News Agent cycle completed successfully ===\n",
                encoding="utf-8",
            )
            app = create_app(config=cfg, start_scheduler=False, log_file=log_file)
            client = app.test_client()

            resp1 = client.get("/")
            resp2 = client.get("/")

        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertEqual(mock_generate.call_count, 1)

        html = resp1.get_data(as_text=True)
        self.assertIn("Coimbatore", html)
        self.assertIn("27.5", html)
        self.assertIn("Global Climate Summit Opens", html)
        self.assertIn("Succeeded at 2026-12-16 15:00:00", html)
        self.assertNotIn("SUPER_SECRET_SMTP_PASS", html)
        self.assertNotIn("SUPER_SECRET_GEMINI_KEY", html)

    @patch("web_app.run_once")
    @patch("web_app.generate_briefing")
    @patch("web_app.fetch_all_data")
    def test_refresh_and_send_email_actions(
        self,
        mock_fetch: MagicMock,
        mock_generate: MagicMock,
        mock_run_once: MagicMock,
    ) -> None:
        cfg = _sample_config()
        mock_fetch.return_value = self._sample_data()
        mock_generate.return_value = self._sample_briefing()
        mock_run_once.return_value = True

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "agent.log"
            app = create_app(config=cfg, start_scheduler=False, log_file=log_file)
            client = app.test_client()

            client.get("/")
            refresh_resp = client.post("/refresh", follow_redirects=True)
            self.assertEqual(refresh_resp.status_code, 200)
            self.assertEqual(mock_fetch.call_count, 2)
            mock_run_once.assert_not_called()

            send_resp = client.post("/send-email", follow_redirects=True)
            self.assertEqual(send_resp.status_code, 200)
            mock_run_once.assert_called_once_with(config=cfg)
            self.assertIn("Daily briefing email sent successfully!", send_resp.get_data(as_text=True))

    def test_read_last_email_status_parses_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "agent.log"
            log_file.write_text(
                "2026-12-16 15:10:00 | ERROR    | orchestrator | Step 3 aborted: SMTP authentication failed.\n",
                encoding="utf-8",
            )
            status = read_last_email_status(log_file)
            self.assertIn("Failed at 2026-12-16 15:10:00", status)


if __name__ == "__main__":
    unittest.main()
