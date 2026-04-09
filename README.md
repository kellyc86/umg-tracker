# UMG Artist Intelligence Platform — Version 1

A professional weekly music intelligence platform built for Universal Music Group A&R teams. Monitors artists across Spotify, Instagram, 16 curated music publications, and official music charts, delivering personalised weekly email digests and a live web dashboard.

Built for UCL MSIN0166 Data Engineering. Architecture follows the ETL pattern from course notebooks and the reliability/scalability/maintainability framework from Kleppmann's *Designing Data-Intensive Applications*.

---

## What it does

The platform runs a weekly automated pipeline that:

1. **Fetches chart data** from Apple Music UK Top 40, Apple Music US Top 100, and Billboard Hot 100 — detecting new entrants as they first appear
2. **Pulls Spotify data** (follower counts, popularity scores) for every tracked artist via the official Spotify Web API
3. **Scrapes Instagram public profiles** for follower counts and engagement rates using Instaloader
4. **Ingests press coverage** from 16 music publications (Pitchfork, Rolling Stone, NME, The FADER, Stereogum, MBW, and more) via RSS feeds with 14-day recency weighting
5. **Computes momentum scores** — a weighted signal combining Spotify velocity, press coverage, Instagram engagement, and chart bonus points
6. **Sends personalised Monday email digests** to subscribers via SendGrid
7. **Serves a live web dashboard** via FastAPI with artist tracking, chart views, discovery pool, and press feed

---

## Architecture

```
Data Sources
  Spotify Web API (official)          →  spotipy
  Instagram public profiles           →  instaloader
  16 press RSS feeds                  →  feedparser + BeautifulSoup
  Apple Music charts (JSON API)       →  urllib
  Billboard Hot 100                   →  Playwright (headless Chromium)
        ↓
SQLite staging (append-only, every row timestamped)
        ↓
DuckDB + Parquet (weekly analytical snapshots)
        ↓
FastAPI backend  →  SendGrid email + web dashboard
```

**Two artist pools:**
- **Subscriber pool** — explicitly added via the website, personalised weekly tracking, no cap
- **Discovery pool** — found via Spotify editorial playlists, chart new entrants, and press mentions (cap: 500 artists, lowest momentum score deactivated when cap reached)

**Momentum score formula:**

| Signal | Subscriber weight | Discovery pool weight |
|---|---|---|
| Spotify velocity | 60% | 40% |
| Instagram engagement | 30% | 10% |
| Press coverage (14 days) | 10% | 50% |
| Chart bonus (additive) | +0–10 pts | +0–10 pts |

Score bands: 70–100 breakout territory · 40–69 active momentum · 0–39 monitoring

---

## Tech stack

| Layer | Technology |
|---|---|
| Data ingestion | Python, spotipy, instaloader, feedparser, Playwright |
| Staging database | SQLite (append-only) |
| Analytics | DuckDB + Apache Parquet |
| API | FastAPI |
| Email | SendGrid (Jinja2 HTML templates) |
| Frontend | Vanilla HTML/CSS/JS |
| Deployment (Phase 2) | Docker + GitHub Actions |

---

## Running locally

### Prerequisites

```bash
pip install -r requirements.txt
playwright install chromium
```

### Configuration

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

Required variables:
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` — from [developer.spotify.com](https://developer.spotify.com)
- `SENDGRID_API_KEY` — from SendGrid (email delivery)
- `EMAIL_FROM` — sender address verified in your SendGrid account

### First run

```bash
python setup_demo.py                    # create database schema + seed demo artists
python run_pipeline.py --mode prototype # run the full pipeline
uvicorn api.main:app --reload --port 8000
```

Open `website/index.html` in a browser or visit `http://localhost:8000/docs` for the API explorer.

### Weekly schedule

The pipeline is designed to run every Monday at 7am via the included scheduler or GitHub Actions workflow (Phase 2 deployment).

---

## Capabilities (Version 1)

- **Chart intelligence** — weekly new entrant detection across UK and US charts, stored with position history
- **Cross-source momentum scoring** — composite signal across Spotify, Instagram, press, and charts; prevents single-source bias
- **NER-based press entity extraction** — identifies artists mentioned in articles using named entity recognition with false-positive filtering
- **Discovery pool** — automatically surfaces new artists entering the radar; deactivates low scorers when the 500-artist cap is reached
- **Personalised email digests** — subscriber-specific weekly reports with chart movement, momentum trend, and press highlights
- **Live web dashboard** — artist tracking, momentum leaderboard, chart positions, artists to watch, and press feed
- **Append-only staging** — every data point timestamped; full audit trail; no overwrites
- **Event-time press filtering** — articles filtered by `published_at` not `fetched_at` (Kleppmann principle)
- **Docker-ready** — `Dockerfile` and `docker-compose.yml` included for containerised deployment

---

## Known limitations (Version 1)

### Spotify Development Mode restriction
The Spotify Web API operates in **Development Mode** by default. In this mode, the API returns only `{id, name, type}` for artist objects — follower counts and popularity scores are stripped from responses.

**Impact:** Spotify-based momentum components fall back to stored reference snapshots where available, or default to 0 for new artists. Momentum scores are computed but Spotify velocity is effectively zero for most artists.

**Resolution for Version 2:** Apply for [Extended Quota Mode](https://developer.spotify.com/documentation/web-api/concepts/quota-modes) on the Spotify Developer Dashboard. This requires a brief description of the application. Once approved, full follower and popularity data becomes available in real time.

This is an API access tier restriction, not a code bug. The platform is architected to work correctly once Extended Quota Mode is granted — no structural changes required.

### Instagram rate limiting
Instagram's public profile endpoints apply aggressive rate limiting to anonymous scraping. The platform handles this gracefully (60-second backoff, single retry, then stores `null` with `rate_limited=1` flag), but some weeks Instagram data may be unavailable for some artists.

**Resolution for Version 2:** Integrate the official Meta Graph API with OAuth for reliable, policy-compliant data access.

### Spotify stream counts unavailable
Spotify's public API does not expose stream counts, monthly listener counts, demographics, or skip rates. These require Spotify for Artists access with direct artist consent and are not available via the Web API.

### Static GitHub Pages demo
The web dashboard (`website/index.html`) fetches live data from the FastAPI backend. When viewed as a static GitHub Pages page without the backend running, it displays in demo mode. To see live data, run the backend locally per the instructions above.

---

## Version 2 roadmap

**Data quality**
- Apply for Spotify Extended Quota Mode — unlocks real follower counts, popularity scores, and monthly listeners
- Integrate Meta Graph API for reliable, authenticated Instagram data
- Add TikTok Creator Marketplace API for short-form video signal
- Wikipedia pageview API for broader cultural momentum signal

**Intelligence**
- Multi-week momentum trend lines (currently single-week snapshot)
- Genre classification and genre-specific breakout scoring
- Artist similarity clustering (find emerging artists similar to subscriber favourites)
- Sentiment analysis on press mentions (positive vs neutral vs negative coverage)
- Chart trajectory modelling (rising vs declining vs stalling)

**Platform**
- Subscriber self-service artist management (add/remove via email link)
- Artist detail pages with full history view
- Configurable alert thresholds per subscriber
- Exportable weekly reports (PDF/CSV)

**Infrastructure**
- Migrate from SQLite to PostgreSQL for multi-user production deployment
- Add Redis caching layer for the API
- Prometheus metrics + Grafana dashboard for pipeline monitoring
- Full CI/CD pipeline with test suite

---

## Engineering principles

These principles are enforced throughout the codebase:

1. **Null is not zero** — missing data is `NULL`; true zero is `0.0`
2. **Garbage in, garbage out** — all data validated before insertion
3. **Event time not processing time** — articles filtered by `published_at`, not `fetched_at`
4. **Append-only staging** — every row timestamped, nothing overwritten
5. **All secrets in `.env` only** — never in code, never committed to git
6. **Every external call wrapped in try/except** — one source failing never crashes the pipeline
7. **Correlation is not causation** — momentum scores measure current activity only, never imply prediction

---

## Honest data disclaimer

Metrics based on Spotify's public Web API (follower counts and popularity scores, not stream counts) and Instagram public profile data (follower counts and post engagement visible without login). Chart data from Apple Music's public JSON API and Billboard's website — new entrants tracked weekly. Press coverage from 16 publications, filtered to the past two weeks and weighted by recency. Momentum scores measure current weekly activity only — not predictions of future performance. Full streaming analytics require artist-level API access with direct artist consent.

---

## Project structure

```
umg_tracker/
├── api/
│   └── main.py                   FastAPI backend (all endpoints)
├── database/
│   ├── db.py                     SQLite connection + schema migrations
│   └── parquet/                  DuckDB Parquet snapshots (gitignored)
├── email_service/
│   ├── send_digest.py            Weekly email generation and delivery
│   └── templates/digest.html    Email template (Jinja2)
├── pipeline/
│   ├── ingest/
│   │   ├── charts_ingest.py      Apple Music + Billboard chart scraping
│   │   ├── spotify_ingest.py     Spotify Web API ingestion
│   │   ├── instagram_ingest.py   Instagram public profile scraping
│   │   ├── press_ingest.py       RSS feed ingestion (16 publications)
│   │   └── news_ingest.py        NewsAPI fallback
│   └── transform/
│       ├── compute_momentum.py   Momentum score computation
│       └── press_intelligence.py NER entity extraction + artists to watch
├── scheduler/
│   └── scheduler.py              APScheduler weekly cron
├── website/
│   └── index.html                Web dashboard (vanilla JS)
├── config.py                     Central config (all values from .env)
├── run_pipeline.py               Pipeline entry point
├── setup_demo.py                 First-run schema + seed data setup
├── .env.example                  Credentials template (copy to .env)
├── Dockerfile
└── docker-compose.yml
```

---

*Built by Caroline Kelly · UCL MSIN0166 Data Engineering · Version 1 · 2026*
