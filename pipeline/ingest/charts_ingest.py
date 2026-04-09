"""
charts_ingest.py

Fetches official chart positions from:
  - Apple Music UK Top 40 (replaces officialcharts.com which blocks scrapers)
  - Apple Music US Top 100 (cross-reference with Billboard)
  - billboard.com (Hot 100, Playwright headless Chromium)

Apple Music uses a fully public JSON RSS API — no scraping needed.
Billboard is JavaScript-rendered — Playwright launches headless Chromium.

Runs once per week. New entrant detection: artists appearing in a chart
for the first time this week are flagged as is_new_entry=1.
"""

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

# Windows: force UTF-8 stdout so Unicode artist names don't crash
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ('utf-8', 'utf8'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass

from dotenv import load_dotenv
load_dotenv(dotenv_path=os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    '.env'))

from playwright.sync_api import sync_playwright
from datetime import datetime, date
import urllib.request
import json
import time
from database.db import get_connection


def _safe(text):
    """Return text with non-printable / non-encodable chars replaced."""
    if not text:
        return text
    try:
        text.encode(sys.stdout.encoding or 'utf-8', errors='replace')
        return text
    except Exception:
        return text.encode('ascii', errors='replace').decode('ascii')


# Apple Music public RSS feeds — no auth, no scraping, no bot detection
APPLE_MUSIC_CHARTS = [
    {
        'name':   'UK Singles Top 40',
        'url':    'https://rss.applemarketingtools.com/api/v2/gb/music/most-played/40/songs.json',
        'market': 'UK',
        'source': 'apple_music',
        'limit':  40,
    },
    {
        'name':   'US Top 100',
        'url':    'https://rss.applemarketingtools.com/api/v2/us/music/most-played/100/songs.json',
        'market': 'US',
        'source': 'apple_music',
        'limit':  100,
    },
]


def fetch_apple_music_chart(chart):
    """
    Fetch an Apple Music chart via their public JSON RSS API.
    Returns list of dicts: position, artist_name, track_title, is_new_entry.
    is_new_entry detection happens later against chart_history.
    """
    entries = []
    try:
        req = urllib.request.Request(
            chart['url'],
            headers={'User-Agent': 'Mozilla/5.0 (compatible; UMGTracker/1.0)'}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())

        results = data.get('feed', {}).get('results', [])
        print(f"  Apple Music API: {len(results)} entries for {chart['name']}")

        for i, item in enumerate(results[:chart['limit']]):
            artist_name = item.get('artistName', '').strip()
            track_title = item.get('name', '').strip()
            if artist_name and track_title:
                entries.append({
                    'position':           i + 1,
                    'artist_name':        artist_name,
                    'track_title':        track_title,
                    'last_week_position': None,   # Apple Music API doesn't provide this
                    'weeks_on_chart':     None,
                    'is_new_entry':       False,  # determined against chart_history below
                })

    except Exception as e:
        print(f"  ERROR fetching Apple Music chart {chart['name']}: {e}")

    return entries


def scrape_billboard(page, url):
    """
    Scrape billboard.com Hot 100 chart page using Playwright.
    Returns list of dicts with position, artist, track, last_week, weeks, is_new_entry.
    """
    entries = []
    try:
        page.goto(url, wait_until='networkidle', timeout=60000)

        selectors_to_try = [
            'ul.o-chart-results-list-row',
            '[class*="o-chart-results-list-row"]',
        ]

        rows = []
        for selector in selectors_to_try:
            try:
                page.wait_for_selector(selector, timeout=15000)
                rows = page.query_selector_all(selector)
                if rows:
                    break
            except Exception:
                continue

        if not rows:
            print(f"  WARNING: Could not find Billboard chart rows")
            return entries

        for i, row in enumerate(rows):
            try:
                # h3.c-title contains the track title
                title_el  = row.query_selector('h3.c-title, h3#title-of-a-story')
                # span.c-label.a-no-trucate (note: Billboard CSS typo) contains artist
                artist_el = row.query_selector('span.c-label.a-no-trucate')
                last_wk_el = row.query_selector(
                    'li.o-chart-results-list__item span[class*="last"],'
                    'span[class*="last-week"]'
                )
                wks_el = row.query_selector(
                    'li.o-chart-results-list__item span[class*="wks"],'
                    'span[class*="weeks"]'
                )
                new_el = row.query_selector(
                    '.c-label--new-entry, [class*="new-entry"]'
                )

                title_text   = title_el.inner_text().strip()   if title_el  else None
                artist_text  = artist_el.inner_text().strip()  if artist_el else None
                last_wk_text = last_wk_el.inner_text().strip() if last_wk_el else None
                wks_text     = wks_el.inner_text().strip()     if wks_el    else None
                is_new       = bool(new_el) or last_wk_text in ['-', 'New', '', None]

                if artist_text and title_text:
                    entries.append({
                        'position':           i + 1,
                        'artist_name':        artist_text,
                        'track_title':        title_text,
                        'last_week_position': int(last_wk_text)
                                              if last_wk_text and last_wk_text.isdigit()
                                              else None,
                        'weeks_on_chart':     int(wks_text)
                                              if wks_text and wks_text.isdigit()
                                              else None,
                        'is_new_entry':       is_new,
                    })
            except Exception as e:
                print(f"  WARNING: Could not parse Billboard row: {e}")
                continue

    except Exception as e:
        print(f"  ERROR scraping {url}: {e}")

    return entries


def is_new_chart_entrant(conn, artist_name, chart_name):
    """
    True if this artist has never appeared in this chart before
    (looking back more than 6 days to exclude today's run).
    """
    count = conn.execute(
        """SELECT COUNT(*) FROM chart_history
           WHERE LOWER(artist_name) = LOWER(?)
           AND chart_name = ?
           AND chart_date < date('now', '-6 days')""",
        (artist_name, chart_name)
    ).fetchone()[0]
    return count == 0


def _fetch_spotify_for_new_entrant(conn, artist_id, artist_name, sp):
    """
    Immediately fetch a Spotify snapshot for a brand-new chart entrant.
    Called right after the artist row is created so momentum scoring has
    real data from the first run.
    """
    if sp is None:
        return
    try:
        results = sp.search(q=f"artist:{artist_name}", type="artist", limit=3)
        items   = results.get("artists", {}).get("items", [])
        for item in items:
            # Match by name (case-insensitive, partial ok)
            returned = item.get("name", "").lower()
            searched = artist_name.lower()
            if returned == searched or searched in returned or returned in searched:
                followers_data = item.get("followers") or {}
                followers  = followers_data.get("total", 0) if isinstance(followers_data, dict) else 0
                popularity = item.get("popularity", 0) or 0
                spotify_id = item["id"]

                # Store Spotify ID on the artist row
                conn.execute(
                    "UPDATE artists SET spotify_id = ? WHERE id = ?",
                    (spotify_id, artist_id)
                )

                if followers > 0 or popularity > 0:
                    conn.execute(
                        """INSERT INTO spotify_snapshots
                           (artist_id, fetched_at, follower_count,
                            popularity_score, data_quality)
                           VALUES (?, datetime('now'), ?, ?, 'verified')""",
                        (artist_id, followers, popularity)
                    )
                    conn.commit()
                    print(f"    Spotify: {followers:,} followers, pop={popularity}")
                return  # matched — stop searching
    except Exception as e:
        print(f"    Spotify fetch failed for {artist_name}: {e}")


def _store_chart_entries(conn, entries, chart, chart_date, sp=None):
    """Store chart entries and handle discovery pool additions. Returns (stored, new_entrants)."""
    stored = 0
    new_entrants = 0

    for entry in entries:
        artist_name = entry['artist_name']

        confirmed_new = (
            entry['is_new_entry'] or
            is_new_chart_entrant(conn, artist_name, chart['name'])
        )

        existing = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name) = LOWER(?)",
            (artist_name,)
        ).fetchone()

        artist_id = None
        if existing:
            artist_id = existing['id']
        elif confirmed_new:
            pool_count = conn.execute(
                """SELECT COUNT(*) FROM artists
                   WHERE source != 'subscriber' AND is_active = 1"""
            ).fetchone()[0]

            if pool_count >= 500:
                conn.execute(
                    """UPDATE artists SET is_active = 0
                       WHERE id = (
                           SELECT a.id FROM artists a
                           LEFT JOIN weekly_momentum wm ON wm.artist_id = a.id
                           WHERE a.source != 'subscriber' AND a.is_active = 1
                           ORDER BY COALESCE(wm.momentum_score, 0) ASC
                           LIMIT 1
                       )"""
                )
                conn.commit()

            conn.execute(
                """INSERT OR IGNORE INTO artists
                   (name, source, is_active, added_at)
                   VALUES (?, 'chart_entrant', 1, ?)""",
                (artist_name, datetime.utcnow().isoformat())
            )
            conn.commit()
            result = conn.execute(
                "SELECT id FROM artists WHERE LOWER(name) = LOWER(?)",
                (artist_name,)
            ).fetchone()
            if result:
                artist_id = result['id']
                print(
                    f"  NEW CHART ENTRANT: {_safe(artist_name)}"
                    f" ({chart['name']} #{entry['position']})"
                )
                _fetch_spotify_for_new_entrant(conn, artist_id, artist_name, sp)
                new_entrants += 1

        if artist_id:
            conn.execute(
                """INSERT OR REPLACE INTO chart_history
                   (artist_id, artist_name, chart_name, market,
                    chart_position, last_week_position, weeks_on_chart,
                    track_title, is_new_entry, chart_date, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    artist_id, artist_name, chart['name'],
                    chart['market'], entry['position'],
                    entry['last_week_position'], entry['weeks_on_chart'],
                    entry['track_title'],
                    1 if confirmed_new else 0,
                    chart_date, datetime.utcnow().isoformat()
                )
            )
            conn.commit()
            stored += 1

    return stored, new_entrants


def backfill_chart_entrant_spotify(sp=None):
    """
    One-time backfill: fetch Spotify data for existing chart_entrant artists
    that have no spotify snapshot yet.  Run after Fix 3 is deployed.
    """
    if sp is None:
        try:
            from pipeline.ingest.spotify_ingest import get_spotify_client
            sp = get_spotify_client()
        except Exception as e:
            print(f"  Backfill: cannot get Spotify client — {e}")
            return 0

    conn = get_connection()
    missing = conn.execute(
        """SELECT a.id, a.name FROM artists a
           WHERE a.source = 'chart_entrant'
             AND a.is_active = 1
             AND NOT EXISTS (
                 SELECT 1 FROM spotify_snapshots s WHERE s.artist_id = a.id
             )"""
    ).fetchall()

    print(f"  Backfill: {len(missing)} chart entrants without Spotify data")
    filled = 0
    for row in missing:
        _fetch_spotify_for_new_entrant(conn, row['id'], row['name'], sp)
        filled += 1
        time.sleep(0.3)

    conn.close()
    print(f"  Backfill complete: {filled} artists updated")
    return filled


def run_charts_ingestion():
    print("\n-- Official Charts Ingestion ---------------------------------")
    conn         = get_connection()
    chart_date   = date.today().isoformat()
    new_entrants  = 0
    total_entries = 0

    # Try to get a Spotify client for immediate new-entrant data fetching
    sp = None
    try:
        from pipeline.ingest.spotify_ingest import get_spotify_client
        sp = get_spotify_client()
        print("  Spotify client ready (new chart entrants will get immediate snapshot)")
    except Exception:
        print("  NOTE: Spotify client unavailable — chart entrants won't get immediate snapshot")

    # -- Apple Music charts (no scraping needed) --
    for chart in APPLE_MUSIC_CHARTS:
        print(f"\n  Fetching: {chart['name']} (Apple Music API)")
        entries = fetch_apple_music_chart(chart)
        if entries:
            stored, new = _store_chart_entries(conn, entries, chart, chart_date, sp=sp)
            total_entries += stored
            new_entrants  += new
            print(f"  Stored {stored} entries, {new} new entrants")
        else:
            print(f"  WARNING: No entries returned for {chart['name']}")
        time.sleep(1)

    # -- Billboard Hot 100 (Playwright) --
    billboard_chart = {
        'name':   'Billboard Hot 100',
        'url':    'https://www.billboard.com/charts/hot-100/',
        'market': 'US',
        'source': 'billboard.com',
    }
    print(f"\n  Scraping: {billboard_chart['name']} (Playwright)")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page    = browser.new_page()
            page.set_extra_http_headers({
                'User-Agent': (
                    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/124.0.0.0 Safari/537.36'
                ),
                'Accept-Language': 'en-US,en;q=0.9',
            })
            entries = scrape_billboard(page, billboard_chart['url'])
            browser.close()

        if entries:
            print(f"  Found {len(entries)} Billboard entries")
            stored, new = _store_chart_entries(conn, entries, billboard_chart, chart_date, sp=sp)
            total_entries += stored
            new_entrants  += new
            print(f"  Stored {stored} entries, {new} new entrants")
        else:
            print(f"  WARNING: No entries returned from Billboard")

    except Exception as e:
        print(f"  ERROR: Billboard scraping failed: {e}")
        print(f"  Pipeline continues without Billboard data.")

    print(f"\n  Charts ingestion complete:")
    print(f"    {total_entries} positions stored")
    print(f"    {new_entrants} new chart entrants discovered")
    conn.close()

    return {'total_entries': total_entries, 'new_entrants': new_entrants}


if __name__ == "__main__":
    run_charts_ingestion()
