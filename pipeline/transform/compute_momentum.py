"""
pipeline/transform/compute_momentum.py

Reads from SQLite staging, computes week-on-week momentum scores,
writes results back to weekly_momentum table and Parquet files.

Uses DuckDB for fast analytical queries - exactly as covered in the
Duck_CRUD notebooks. Parquet files give us the long-term pattern storage.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

import duckdb
import sqlite3
import pandas as pd
from datetime import datetime, timedelta

from config import DB_PATH, PARQUET_DIR, WEIGHT_SPOTIFY, WEIGHT_INSTAGRAM, WEIGHT_NEWS
from config import BREAKOUT_GROWTH_PCT, BREAKOUT_MAX_LISTENERS
from database.db import get_connection

os.makedirs(PARQUET_DIR, exist_ok=True)

def compute_spotify_velocity(conn, artist_id):
    """
    Calculate week-on-week follower growth percentage.
    Uses up to 8 most-recent snapshots of verified/partial quality.
    Returns (change_absolute, change_pct, weeks_available).

    Null is not zero — returns None when insufficient data exists.
    """
    snapshots = conn.execute(
        """SELECT follower_count, popularity_score, fetched_at
           FROM spotify_snapshots
           WHERE artist_id = ?
           AND data_quality IN ('verified', 'partial', 'ok', 'reference_apr2026')
           ORDER BY fetched_at DESC
           LIMIT 8""",
        (artist_id,)
    ).fetchall()

    weeks_available = len(snapshots)

    if weeks_available < 2:
        return None, None, weeks_available

    curr_followers = snapshots[0]["follower_count"] or 0
    prev_followers = snapshots[1]["follower_count"] or 0

    if prev_followers == 0:
        return None, None, weeks_available

    change_abs = curr_followers - prev_followers
    change_pct = round((change_abs / prev_followers) * 100, 2)
    return change_abs, change_pct, weeks_available


def compute_popularity_velocity(conn, artist_id):
    """
    Calculate week-on-week popularity score change.
    A jump from 23 to 31 in one week is the real signal.
    Returns integer delta or None if insufficient data.
    """
    scores = conn.execute(
        """SELECT popularity_score, fetched_at
           FROM spotify_snapshots
           WHERE artist_id = ?
           AND popularity_score IS NOT NULL
           ORDER BY fetched_at DESC
           LIMIT 4""",
        (artist_id,)
    ).fetchall()

    if len(scores) < 2:
        return None

    return (scores[0]["popularity_score"] or 0) - (scores[1]["popularity_score"] or 0)


def compute_spotify_growth(conn, artist_id):
    """
    Compare this week's Spotify snapshot to last week's.
    Returns growth percentage and raw listener counts.
    Also calls compute_spotify_velocity for the velocity fields.
    """
    rows = conn.execute(
        """SELECT monthly_listeners, follower_count, popularity_score, fetched_at
           FROM spotify_snapshots
           WHERE artist_id = ?
           ORDER BY fetched_at DESC
           LIMIT 2""",
        (artist_id,)
    ).fetchall()

    if len(rows) == 0:
        return {"growth_pct": 0, "this_week": 0, "last_week": 0, "popularity": 0,
                "follower_change_abs": None, "follower_change_pct": None,
                "popularity_change": None, "snapshots_available": 0}

    this_week  = rows[0]["monthly_listeners"] or rows[0]["follower_count"] or 0
    last_week  = rows[1]["monthly_listeners"] if len(rows) > 1 else this_week
    last_week  = last_week or rows[1]["follower_count"] if len(rows) > 1 else this_week
    popularity = rows[0]["popularity_score"] or 0

    growth_pct = 0.0
    if last_week and last_week > 0:
        growth_pct = round(((this_week - last_week) / last_week) * 100, 2)

    change_abs, change_pct, snaps = compute_spotify_velocity(conn, artist_id)
    pop_change = compute_popularity_velocity(conn, artist_id)

    return {
        "growth_pct":           growth_pct,
        "this_week":            this_week,
        "last_week":            last_week,
        "popularity":           popularity,
        "follower_change_abs":  change_abs,
        "follower_change_pct":  change_pct,
        "popularity_change":    pop_change,
        "snapshots_available":  snaps,
    }

def compute_spotify_component(conn, artist_id):
    """
    Returns a 0-100 Spotify signal for momentum scoring.

    Priority order:
    1. If 2+ snapshots exist with different follower counts → use growth velocity
       normalised over a -50% to +100% range.
    2. If only 1 snapshot (or identical counts) → use popularity_score directly
       (already a 0-100 scale set by Spotify's own editorial algorithm).

    This prevents the 'frozen at 20.0' bug caused by normalise(0, -50, 100) = 33.33
    when growth_pct is 0 because only one snapshot exists.
    """
    snapshots = conn.execute(
        """SELECT follower_count, popularity_score FROM spotify_snapshots
           WHERE artist_id = ?
           ORDER BY fetched_at DESC LIMIT 2""",
        (artist_id,)
    ).fetchall()

    if not snapshots:
        return 0.0

    popularity = float(snapshots[0]['popularity_score'] or 0)

    if len(snapshots) >= 2:
        curr = snapshots[0]['follower_count'] or 0
        prev = snapshots[1]['follower_count'] or 0
        if prev > 0 and curr != prev:
            growth_pct = ((curr - prev) / prev) * 100
            return normalise(growth_pct, -50, 100)

    # Only 1 snapshot or flat counts → popularity is the best signal we have
    return popularity


def compute_press_mentions(conn, artist_name):
    """
    Count press articles mentioning this artist in the 14-day window.
    Checks both the structured artists_mentioned field and the article title
    so subscriber-tracked artists are captured even without NER tagging.
    """
    row = conn.execute(
        """SELECT COUNT(*) as cnt FROM press_articles
           WHERE published_at >= datetime('now', '-14 days')
             AND (
                 LOWER(artists_mentioned) LIKE LOWER('%' || ? || '%')
              OR LOWER(article_title)     LIKE LOWER('%' || ? || '%')
             )""",
        (artist_name, artist_name)
    ).fetchone()
    return row['cnt'] if row else 0


def compute_chart_bonus(conn, artist_id):
    """
    Returns 0-40 bonus points based on best chart position in the past 7 days.
    Used as an additive boost (capped so it can't swamp the base score).
      #1-10  → 30 pts
      #11-40 → 20 pts
      #41+   → 10 pts
      New entry this week → +10 pts
    """
    row = conn.execute(
        """SELECT MIN(chart_position) as best_pos,
                  MAX(is_new_entry)   as new_entry
           FROM chart_history
           WHERE artist_id = ?
             AND chart_date >= date('now', '-7 days')""",
        (artist_id,)
    ).fetchone()

    if not row or row['best_pos'] is None:
        return 0.0

    pos = row['best_pos']
    pts = 30.0 if pos <= 10 else (20.0 if pos <= 40 else 10.0)
    if row['new_entry']:
        pts = min(40.0, pts + 10.0)
    return pts


def compute_instagram_engagement(conn, artist_id):
    """Return the most recent engagement rate for an artist."""
    row = conn.execute(
        """SELECT engagement_rate FROM instagram_snapshots
           WHERE artist_id = ?
           ORDER BY fetched_at DESC LIMIT 1""",
        (artist_id,)
    ).fetchone()
    if row and row["engagement_rate"]:
        return row["engagement_rate"]
    return 0.0

def compute_news_count(conn, artist_id):
    """Return total article count from the most recent news snapshot."""
    row = conn.execute(
        """SELECT SUM(article_count) as total FROM news_snapshots
           WHERE artist_id = ?
           AND fetched_at = (
               SELECT MAX(fetched_at) FROM news_snapshots WHERE artist_id = ?
           )""",
        (artist_id, artist_id)
    ).fetchone()
    return row["total"] if row and row["total"] else 0

def normalise(value, min_val, max_val):
    """Normalise a value to 0-100 range."""
    if max_val == min_val:
        return 50.0
    return max(0.0, min(100.0, ((value - min_val) / (max_val - min_val)) * 100))

def run_transform():
    """
    Main transform function.
    Reads all artist snapshots, computes momentum scores,
    writes to weekly_momentum table and Parquet.
    """
    print("\n" + "="*60)
    print("  TRANSFORM: Computing Momentum Scores")
    print("="*60)

    conn       = get_connection()
    week_start = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
    results    = []

    artists = conn.execute(
        "SELECT id, name FROM artists WHERE is_active = 1"
    ).fetchall()

    if not artists:
        print("  No active artists to process.")
        conn.close()
        return []

    for artist in artists:
        aid  = artist["id"]
        name = artist["name"]

        spotify    = compute_spotify_growth(conn, aid)
        instagram  = compute_instagram_engagement(conn, aid)
        news_count = compute_news_count(conn, aid)

        # --- Revised scoring (Fix 2: prevents freeze at 20.0) ---
        # spotify_component uses popularity fallback when only 1 snapshot exists
        spotify_component = compute_spotify_component(conn, aid)
        instagram_score   = normalise(instagram, 0, 20)
        press_count       = compute_press_mentions(conn, name)
        press_score       = min(100.0, press_count * 15.0)   # 7 articles → 100
        chart_bonus       = compute_chart_bonus(conn, aid)

        # Select weights by artist pool
        source_row = conn.execute(
            "SELECT source FROM artists WHERE id = ?", (aid,)
        ).fetchone()
        source = source_row['source'] if source_row else 'subscriber'

        if source == 'subscriber':
            # Subscriber formula: spotify-led
            raw = (
                spotify_component * WEIGHT_SPOTIFY   +
                instagram_score   * WEIGHT_INSTAGRAM +
                press_score       * WEIGHT_NEWS
            )
        else:
            # Discovery pool: press-weighted to correct popularity bias
            raw = (
                press_score       * 0.50 +
                spotify_component * 0.40 +
                instagram_score   * 0.10
            )

        # Chart bonus: additive, capped at 100
        momentum = round(min(100.0, raw + chart_bonus * 0.25), 1)

        # Breakout flag: meaningful growth + still a smaller artist
        breakout = (
            spotify["growth_pct"] >= BREAKOUT_GROWTH_PCT and
            0 < spotify["this_week"] < BREAKOUT_MAX_LISTENERS
        )

        result = {
            "artist_id":            aid,
            "artist_name":          name,
            "week_start":           week_start,
            "spotify_growth_pct":   spotify["growth_pct"],
            "listeners_this_week":  spotify["this_week"],
            "listeners_last_week":  spotify["last_week"],
            "popularity_score":     spotify["popularity"],
            "instagram_engagement": instagram,
            "news_article_count":   news_count,
            "momentum_score":       momentum,
            "breakout_flag":        1 if breakout else 0,
            "follower_change_abs":  spotify["follower_change_abs"],
            "follower_change_pct":  spotify["follower_change_pct"],
            "popularity_change":    spotify["popularity_change"],
            "snapshots_available":  spotify["snapshots_available"],
        }

        # Upsert into weekly_momentum
        conn.execute(
            """INSERT OR REPLACE INTO weekly_momentum
               (artist_id, week_start, spotify_growth_pct, instagram_engagement,
                news_article_count, momentum_score, breakout_flag,
                listeners_this_week, listeners_last_week,
                follower_change_abs, follower_change_pct,
                popularity_change, snapshots_available)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                aid, week_start,
                result["spotify_growth_pct"],
                result["instagram_engagement"],
                result["news_article_count"],
                result["momentum_score"],
                result["breakout_flag"],
                result["listeners_this_week"],
                result["listeners_last_week"],
                result["follower_change_abs"],
                result["follower_change_pct"],
                result["popularity_change"],
                result["snapshots_available"],
            )
        )

        flag_str = " ** BREAKOUT **" if breakout else ""
        print(f"  {name:30s} score: {momentum:5.1f} | "
              f"Spotify cmp: {spotify_component:.0f} | "
              f"Press: {press_count} articles | "
              f"IG: {instagram:.2f}%{flag_str}")

        results.append(result)

    conn.commit()
    conn.close()

    # Write to Parquet for long-term pattern storage
    if results:
        df = pd.DataFrame(results)
        parquet_path = os.path.join(
            PARQUET_DIR,
            f"momentum_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.parquet"
        )
        df.to_parquet(parquet_path, index=False)
        print(f"\n  [OK] Parquet snapshot saved: {os.path.basename(parquet_path)}")

        # DuckDB: query all historical Parquet for trend analysis
        try:
            duck = duckdb.connect()
            all_parquet = os.path.join(PARQUET_DIR, "*.parquet")
            trend_df = duck.execute(
                f"""SELECT artist_name,
                          COUNT(*) as weeks_tracked,
                          AVG(momentum_score) as avg_momentum,
                          MAX(momentum_score) as peak_momentum,
                          MAX(spotify_growth_pct) as peak_growth_pct
                   FROM read_parquet('{all_parquet}')
                   GROUP BY artist_name
                   ORDER BY avg_momentum DESC"""
            ).df()
            print("\n  Historical momentum summary (all weeks tracked):")
            print(trend_df.to_string(index=False))
            duck.close()
        except Exception as e:
            print(f"  NOTE: DuckDB historical query skipped (not enough data yet): {e}")

    print(f"\n  Transform complete: {len(results)} artists scored")
    print("="*60 + "\n")
    return results

# Alias so run_pipeline.py and external scripts can call either name
run_momentum_computation = run_transform

if __name__ == "__main__":
    run_transform()
