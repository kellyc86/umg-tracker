# UMG Artist Intelligence Platform — Master Reference

## What this is

A professional weekly music intelligence platform for Universal Music
Group A&R team. Monitors artists across Spotify, Instagram public
profiles, 16 curated music publications, and official music charts.
Delivers personalised weekly email digests every Monday at 7am.
Public website for subscribers to manage their tracked artists.

Built for UCL MSIN0166 Data Engineering. Architecture follows the ETL
pattern from course notebooks and the reliability/scalability/
maintainability framework from Kleppmann's Designing Data-Intensive
Applications.

## Core engineering principles — non-negotiable

1. Null is not zero. Missing data = null. True zero = 0.0. Never confuse.
2. Garbage in garbage out. Validate before inserting. Reject bad data.
3. Event time not processing time. Filter articles by published_at not
   fetched_at. Kleppmann Chapter 11: confusing these leads to bad data.
4. Append-only staging. Every row timestamped. Nothing overwritten ever.
5. All secrets in .env only. Never in code. Never committed to git.
6. Every external call in try/except. One failure never crashes pipeline.
7. Correlation is not causation. Momentum scores measure current activity
   only. Never imply prediction.
8. Discovery pool cap: maximum 500 artists. Lowest scorers deactivated
   when cap reached.

## Deployment strategy — IMPORTANT

Build and debug locally first. Add GitHub Actions at the very end.

  Phase 1 (NOW): Build and fix everything locally in VSCode + Claude Code
  Phase 2 (FINAL STEP): Push to GitHub, add secrets to repo Settings,
    enable GitHub Actions workflow for Monday 7am scheduled runs.

Dockerfile and docker-compose.yml created now (cost nothing locally).
GitHub Actions workflow file created now but NOT activated until Phase 2
— after everything works locally and emails are confirmed delivered.
Never debug cloud infrastructure and application bugs simultaneously.

## Architecture

Data Sources:
  Spotify Web API (official)
  Instagram public profiles (instaloader)
  16 press RSS feeds (feedparser + BeautifulSoup fallback)
  Official Charts website (Playwright — JavaScript-rendered)
  Billboard website (Playwright — JavaScript-rendered)
        ↓
SQLite staging (append-only, every row timestamped)
        ↓
DuckDB + Parquet (weekly analytical snapshots)
        ↓
FastAPI backend → SendGrid email + GitHub Pages website
Deployment (Phase 2): GitHub Actions + Docker

## Two artist pools

Pool 1 — Subscriber tracked artists
Explicitly added via website. Personalised weekly tracking.
source = 'subscriber'. No cap.

Pool 2 — Discovery pool (CAP: 500 maximum)
Found via Spotify editorial playlists, chart new entrants, press mentions.
source = 'editorial_discovery', 'chart_entrant', or 'press_mention'
When cap reached: deactivate lowest momentum_score first.

## Data sources

### Spotify Web API
Library: spotipy | Auth: SpotifyClientCredentials
Keys: SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET in .env

Provides: follower count, popularity 0-100, top tracks per market,
new releases, editorial playlist contents.

Does NOT provide: stream counts, demographics, skip rates.
All require Spotify for Artists with direct artist consent.

### Spotify editorial playlists (Category A — Discovery)
Cross-genre, curated weekly by Spotify editors.
No genre-specific playlists. Full regional breadth only.

UK & Ireland (one combined market, two separate playlists):
  New Music Friday UK:      37i9dQZF1DX4feR6wC5nKU
  New Music Friday Ireland: 7fvyLeu1Q1CHDpH8HAKsn5
  Hot Hits UK:              37i9dQZF1DXc1AG7a0TKQT

USA:
  New Music Friday US:      37i9dQZF1DX4qTVuINsO5p
  Today's Top Hits:         37i9dQZF1DXcBWIGoYBM5M

Europe (three national markets):
  New Music Friday DE:      37i9dQZF1DX6OfwdaGMoUj
  New Music Friday FR:      37i9dQZF1DXb7QmALpRYs3
  New Music Friday SE:      37i9dQZF1DX1vSJnMeoy3V

Asia:
  New Music Friday JP:      37i9dQZF1DXc57cuGAMEkA
  New Music Friday IN:      37i9dQZF1DX0yYp5zRxNKk
  New Music Friday ID:      37i9dQZF1DX2ENAPP1Tyed

South America:
  New Music Friday BR:      37i9dQZF1DXbITWG1ZJKYt
  New Music Friday MX:      37i9dQZF1DX4MBCXNZJRuJ

### Official charts websites (Category B — Chart monitoring)
These sites are the PRIMARY source of chart data — they publish
position, movement, and new entry flags before anything else.

Both sites are JavaScript-rendered (Nuxt.js / React). Simple
requests + BeautifulSoup will not work. Use Playwright.

Sources to scrape weekly (once per run, Friday charts update):
  UK Singles Chart Top 40:
    https://www.officialcharts.com/charts/singles-chart/
  UK Albums Chart:
    https://www.officialcharts.com/charts/albums-chart/
  Billboard Hot 100 (USA):
    https://www.billboard.com/charts/hot-100/

Data to extract per chart entry:
  position (integer: 1-100/40)
  artist_name (string)
  track_title (string)
  last_week_position (integer or null if new)
  weeks_on_chart (integer)
  is_new_entry (boolean: True if last_week_position is null
                or page shows "New Entry" / "New" label)
  chart_name (string: 'UK Singles Top 40', 'Billboard Hot 100', etc.)
  chart_date (date: the week this chart refers to)
  market (string: 'UK', 'US')

New entrant detection logic:
  is_new_entry = True means first appearance in this chart.
  These are the signal. Established artists holding position are not.

Cross-reference with subscriber artists:
  After scraping, check each chart entry against subscriber_artists.
  If a subscriber's artist appears: flag in their weekly email with
  position and movement.

For discovery pool:
  If is_new_entry = True AND artist not in our database:
    INSERT with source = 'chart_entrant'
    Run immediate Spotify + Instagram check

### Instagram public profiles
Library: instaloader | Anonymous | Public profiles only

Provides: follower count, following count, post count,
likes per post, comments per post, captions, verified status.

Does NOT provide: reach, impressions, story views, saves,
shares, demographics. Require Meta Graph API OAuth.

Rate limiting: random.uniform(20, 35) seconds between artists.
On 403: wait 60s, retry once, then store all null + rate_limited=1.
engagement_rate = null if ANY of (likes, comments, followers) is null.
When rate_limited=1, email shows:
  "Instagram: Data unavailable this week —
   will retry on next collection cycle."

### Press RSS feeds — 16 publications, one global pool
Publications are one global pool. Regional breakdown comes from
Spotify market data and chart geography — not press geography.

Tier 1 (weight 0.85-1.0):
  Pitchfork:         https://pitchfork.com/feed/feed-news/rss
  Pitchfork Reviews: https://pitchfork.com/feed/feed-album-reviews/rss
  Rolling Stone:     https://www.rollingstone.com/music/feed/
  NME:               https://www.nme.com/news/music/feed
  Pigeons & Planes:  https://www.pigeonsandplanes.com/feed
  Dazed:             https://www.dazeddigital.com/rss
  The FADER:         https://www.thefader.com/rss

Tier 2 (weight 0.70-0.85):
  Stereogum:         https://www.stereogum.com/feed/
  MBW:               https://www.musicbusinessworldwide.com/feed/
  Billboard:         https://www.billboard.com/feed/
  Guardian Music:    https://www.theguardian.com/music/rss
  Consequence:       https://consequence.net/feed/
  Line of Best Fit:  https://www.thelineofbestfit.com/rss

Tier 3 (weight 0.65-0.70):
  DIY Magazine:      https://diymag.com/feed
  Clash Music:       https://www.clashmusic.com/feed/
  Bandcamp Daily:    https://daily.bandcamp.com/feed

## Article time window — 14 days with recency weighting

Kleppmann Chapter 11: event time not processing time.
14-day sliding window. Recency weighted.

Collection cutoff: published_at >= datetime('now', '-14 days')
Skip any article without published_at — cannot be placed in window.

recency_weight = source_weight × recency_multiplier
  days 1-7:   multiplier = 1.0 (full weight)
  days 8-14:  multiplier = 0.5 (half weight)

All queries: WHERE published_at >= datetime('now', '-14 days')
             ORDER BY recency_weight DESC, published_at DESC

Display: "past two weeks across 16 publications"

## Momentum score

Weighted indicator of current activity. NOT a prediction.

Three bands:
  70-100: Breakout territory
  40-69:  Active momentum
  0-39:   Monitoring

For subscriber tracked artists:
  spotify_velocity × 0.60
  instagram_eng    × 0.30
  press_score      × 0.10

For discovery pool (corrects pop bias):
  press_score      × 0.50
  spotify_velocity × 0.40
  instagram_eng    × 0.10

Breakout flag: spotify_velocity_pct >= 15 AND follower_count < 2,000,000

## Database schema — key tables

artists (with source column: 'subscriber'|'editorial_discovery'|'chart_entrant'|'press_mention')
subscribers, subscriber_artists,
spotify_snapshots, instagram_snapshots (with rate_limited column),
press_articles (with recency_weight column — event time, 14-day window),
press_snapshots, press_weekly_summary, artists_to_watch,
chart_history (chart positions and new entrants),
weekly_momentum, email_log, unsubscribe_tokens,
pipeline_runs, pipeline_validation_failures

## Security

.env: all credentials — never in code
.gitignore: .env, staging.db, parquet/
GitHub Secrets: used in Actions workflow — never in code
Unsubscribe tokens: UUID4, stored hashed

## How to run locally

pip install playwright && playwright install chromium
python setup_demo.py
python run_pipeline.py --mode prototype
uvicorn api.main:app --reload --port 8000

## Honest data disclaimer

"Metrics based on Spotify's public Web API (follower counts and
popularity scores, not stream counts) and Instagram public profile
data (follower counts and post engagement visible without login).
Chart data scraped from the Official Charts website and Billboard
website — new entrants tracked weekly. Press coverage from 16
publications, filtered to the past two weeks and weighted by recency.
Momentum scores measure current weekly activity only — not predictions.
Full streaming analytics require artist-level API access with consent."
