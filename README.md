# Daily Weather & News Email Agent

An Agentic AI Python application that runs daily at **15:58 (`Asia/Kolkata`)**—or immediately on demand with `--now`—to fetch live weather, air quality, and top International & India news (via free RSS feeds), generate a personalized briefing using **Google Gemini (`gemini-2.5-flash`)**, and email it to you as a mobile-friendly HTML briefing via **Gmail SMTP**.

## Architecture

```text
Scheduler (GitHub Actions cron or local schedule @ 15:58 Asia/Kolkata)
   │
   ▼
Orchestrator (orchestrator.py) — logging + up to 3 retries with 5s backoff
   ├── 1. modules/fetch_data.py       (Configured Location + Open-Meteo Weather & AQI)
   │      └── modules/fetch_news.py   (RSS feeds: BBC World/News + The Hindu/TOI)
   ├── 2. modules/generate_content.py (Gemini 2.5 Flash JSON briefing + rule-based fallback)
   └── 3. modules/smtp_trigger.py     (HTML + plain-text MIME email via Gmail STARTTLS)
```

---

## Project Structure

```text
weather_agent/
  .github/workflows/
    daily-weather.yml           # GitHub Actions workflow (15:58 IST daily + manual trigger)
  main.py                       # Entry point (supports --now for single run & exit code)
  web_app.py                    # Local Flask dashboard + background daily scheduler
  orchestrator.py               # Coordinates fetch -> generate -> send with retries
  config.py                     # Loads and validates environment / .env configuration
  modules/
    fetch_data.py               # Configured location, Open-Meteo weather/AQI, and news
    fetch_news.py               # RSS news fetcher with primary & fallback feeds
    generate_content.py         # Gemini prompt, strict JSON parsing, Python fallback
    smtp_trigger.py             # Email rendering & Gmail SMTP delivery
  templates/
    dashboard.html              # Responsive Flask dashboard (inline CSS)
    email_template.html         # Responsive inline-CSS HTML email template
  tests/
    test_modules.py             # Mocked unit tests for all modules
  logs/
    agent.log                   # Generated at runtime (git-ignored)
  .env.example                  # Environment variable template (no secrets)
  .gitignore
  requirements.txt
  README.md
```

---

## Step 1: Get Your API Keys & Gmail App Password

### 1. Gmail App Password (`SMTP_PASSWORD`)
Gmail blocks regular account passwords for third-party scripts. You must generate a 16-character App Password:
1. Go to [Google Account Security](https://myaccount.google.com/security).
2. Enable **2-Step Verification** if it is not already turned on.
3. Search for **App passwords** in the Google Account search bar (or visit [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)).
4. Enter an app name such as `Weather Agent` and click **Create**.
5. Copy the 16-character password (remove spaces if desired) into `SMTP_PASSWORD`.

### 2. Google Gemini API Key (`GEMINI_API_KEY`)
1. Open [Google AI Studio](https://aistudio.google.com/apikey).
2. Sign in and click **Create API key**.
3. Copy the key into `GEMINI_API_KEY`.

### 3. Weather, Air Quality & News
No API keys are required! Weather & AQI use Open-Meteo, and news uses free public RSS feeds (BBC News, The Hindu, Times of India).

---

## Deploy on GitHub Actions

You can run this agent completely free in the cloud using GitHub Actions—no always-on PC required.

### 1. Create a Private Repository
1. Create a new **private** repository on GitHub (for example, `daily-weather-news-agent`).
2. Push this project to your private repository (ensure `.env` is never committed; `.gitignore` excludes it).

### 2. Add Repository Secrets and Variables
In your GitHub repository, go to **Settings → Secrets and variables → Actions**:

Under the **Secrets** tab (**Repository secrets**), add:
- `SMTP_USER`: Your Gmail address (e.g., `you@gmail.com`)
- `SMTP_PASSWORD`: Your 16-character Gmail App Password
- `EMAIL_FROM`: Sender email address (usually same as `SMTP_USER`)
- `EMAIL_TO`: Recipient email address

- `GEMINI_API_KEY`: Your Google Gemini API key

Under the **Variables** tab (**Repository variables**), add:
- `GEMINI_MODEL`: `gemini-2.5-flash`
- `FALLBACK_LAT`: `11.0168` (or your city's latitude)
- `FALLBACK_LON`: `76.9558` (or your city's longitude)
- `FALLBACK_CITY`: `Coimbatore` (or your city's name)

> Fixed settings (`SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `TIMEZONE=Asia/Kolkata`, `USE_FALLBACK_LOCATION=true`) are already configured in `.github/workflows/daily-weather.yml`.

### 3. Run the Workflow Manually
1. Open the **Actions** tab in your GitHub repository.
2. Select **Daily Weather and News Email** from the left sidebar.
3. Click **Run workflow** → **Run workflow**.
4. Click into the running job to watch the console logs and confirm it finishes with a green checkmark.

### 4. Schedule Timing (UTC vs IST)
GitHub Actions `schedule` cron expressions always use **UTC**, not local time.
- The workflow is configured with `cron: "28 10 * * *"` because **10:28 UTC = 15:58 IST** (`Asia/Kolkata`, UTC+5:30).
- **Note:** GitHub Actions scheduled cron runs are best-effort and can be delayed by several minutes (sometimes 5–20+ minutes) during peak load on GitHub-hosted runners.

---

## Local Setup & Testing (Windows)

Open PowerShell inside the project folder:

```powershell
# 1. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your local .env file from the template
Copy-Item .env.example .env
notepad .env
```

### Run unit tests (no real API keys or internet needed)
```powershell
python -m unittest discover -s tests -v
```

### Run one live cycle immediately
```powershell
python main.py --now
```

### Run the daily scheduler locally in the foreground
```powershell
python main.py
```
It will display the next scheduled run time in `Asia/Kolkata` (`15:58`) and check every 30 seconds. Logs are saved to `logs/agent.log`.

### Run the local web dashboard + daily scheduler
```powershell
python web_app.py
```
Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. It runs on localhost only, caches API fetches for 10 minutes, lets you refresh data or send an email immediately, and runs the daily `15:58` scheduler in a background thread.
