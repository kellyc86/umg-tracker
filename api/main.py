"""
api/main.py — A&R Intelligence Platform FastAPI backend
"""
import os, sys, json as _json
from datetime import datetime, timedelta
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from database.db import get_connection

app = FastAPI(title="A&R Intelligence API", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def rows(query, params=()):
    conn = get_connection()
    try:
        result = [dict(r) for r in conn.execute(query, params).fetchall()]
        return result
    finally:
        conn.close()


def one(query, params=()):
    conn = get_connection()
    try:
        r = conn.execute(query, params).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    conn = get_connection()
    try:
        artists = conn.execute(
            "SELECT COUNT(*) FROM artists WHERE is_active=1"
        ).fetchone()[0]
        articles = conn.execute('''
            SELECT COUNT(*) FROM press_articles
            WHERE published_at >= datetime('now','-14 days')
        ''').fetchone()[0]
        run = conn.execute('''
            SELECT completed_at, status, mode
            FROM pipeline_runs
            ORDER BY started_at DESC LIMIT 1
        ''').fetchone()
        spotify_live = conn.execute('''
            SELECT COUNT(*) FROM spotify_snapshots
            WHERE follower_count > 0
            AND data_quality IN ('verified','ok','reference_apr2026')
        ''').fetchone()[0]
        chart_entries = conn.execute('''
            SELECT COUNT(*) FROM chart_history
            WHERE is_new_entry = 1
            AND chart_date >= date('now','-7 days')
        ''').fetchone()[0]
        return {
            "status": "ok",
            "artists_tracked": artists,
            "articles_this_fortnight": articles,
            "spotify_live_snapshots": spotify_live,
            "new_chart_entries_this_week": chart_entries,
            "last_run": dict(run) if run else None,
            "timestamp": datetime.utcnow().isoformat()
        }
    finally:
        conn.close()


# ── Top 10 Momentum ───────────────────────────────────────────────────────────

@app.get("/momentum/latest")
def momentum_latest():
    conn = get_connection()
    try:
        result = conn.execute('''
            SELECT
                a.name as artist_name,
                a.source,
                COALESCE(wm.momentum_score, 0) as momentum_score,
                COALESCE(wm.spotify_growth_pct, 0) as spotify_growth_pct,
                COALESCE(wm.breakout_flag, 0) as breakout_flag,
                wm.week_start,
                s.follower_count,
                s.popularity_score,
                s.top_track_name,
                s.data_quality as spotify_data_quality,
                wm.follower_change_abs,
                wm.follower_change_pct,
                wm.popularity_change,
                wm.snapshots_available,
                wm.instagram_engagement,
                (SELECT COUNT(*) FROM press_articles pa
                 WHERE pa.artists_mentioned LIKE '%'||a.name||'%'
                 AND pa.published_at >= datetime('now','-14 days')
                ) as press_mentions,
                (SELECT GROUP_CONCAT(pa2.playlist_name, ', ')
                 FROM playlist_appearances pa2
                 WHERE pa2.artist_id = a.id AND pa2.is_new_this_week = 1
                ) as new_playlists_this_week,
                CASE
                  WHEN s.data_quality IN ('verified','ok','reference_apr2026')
                       AND julianday('now') - julianday(s.fetched_at) < 2
                       THEN 'high'
                  WHEN s.data_quality IN ('verified','ok','reference_apr2026')
                       AND julianday('now') - julianday(s.fetched_at) < 7
                       THEN 'medium'
                  WHEN s.data_quality = 'partial' THEN 'low'
                  WHEN s.fetched_at IS NULL THEN 'none'
                  ELSE 'stale'
                END as spotify_confidence,
                CASE
                  WHEN ig.rate_limited = 1      THEN 'blocked'
                  WHEN ig.follower_count IS NULL THEN 'none'
                  WHEN julianday('now') - julianday(ig.fetched_at) < 7 THEN 'medium'
                  ELSE 'stale'
                END as instagram_confidence,
                (SELECT ch.chart_name FROM chart_history ch
                 WHERE LOWER(ch.artist_name) = LOWER(a.name)
                 ORDER BY ch.chart_date DESC LIMIT 1
                ) as current_chart_name,
                (SELECT ch.chart_position FROM chart_history ch
                 WHERE LOWER(ch.artist_name) = LOWER(a.name)
                 ORDER BY ch.chart_date DESC LIMIT 1
                ) as current_chart_position
            FROM weekly_momentum wm
            JOIN artists a ON a.id = wm.artist_id
            LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
              AND s.id = (SELECT id FROM spotify_snapshots
                          WHERE artist_id = a.id AND follower_count > 0
                          ORDER BY fetched_at DESC LIMIT 1)
            LEFT JOIN instagram_snapshots ig ON ig.artist_id = a.id
              AND ig.id = (SELECT id FROM instagram_snapshots
                           WHERE artist_id = a.id
                           ORDER BY fetched_at DESC LIMIT 1)
            WHERE wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
            ORDER BY wm.momentum_score DESC
            LIMIT 20
        ''').fetchall()
        return [dict(r) for r in result]
    finally:
        conn.close()


# ── Artists to Watch ──────────────────────────────────────────────────────────

@app.get("/artists-to-watch")
def artists_to_watch(limit: int = 15):
    conn = get_connection()
    try:
        # Primary: from intelligence table
        primary = conn.execute('''
            SELECT
                atw.artist_name,
                COALESCE(atw.mention_count, 0) as mention_count,
                COALESCE(atw.tier1_mention_count, 0) as tier1_mention_count,
                atw.sources,
                atw.signal_categories,
                atw.primary_story_type,
                atw.intelligence_summary,
                atw.citations,
                atw.top_headline,
                atw.top_url,
                atw.top_source,
                COALESCE(atw.momentum_score, 0) as momentum_score,
                COALESCE(atw.spotify_growth, 0) as spotify_growth,
                atw.follower_count,
                COALESCE(atw.is_new_discovery, 1) as is_new_discovery,
                'intelligence' as data_source
            FROM artists_to_watch atw
            WHERE atw.week_start = (SELECT MAX(week_start) FROM artists_to_watch)
            ORDER BY
                COALESCE(atw.tier1_mention_count, 0) DESC,
                COALESCE(atw.mention_count, 0) DESC
            LIMIT ?
        ''', (limit,)).fetchall()

        results = []
        for r in primary:
            item = dict(r)
            try:
                item['citations'] = _json.loads(r['citations']) if r['citations'] else []
            except Exception:
                item['citations'] = []
            results.append(item)

        # Fallback: pull from press articles if not enough results
        if len(results) < 5:
            fallback = conn.execute('''
                SELECT
                    pa.artists_mentioned as artist_name,
                    COUNT(*) as mention_count,
                    SUM(CASE WHEN pa.source_tier=1 THEN 1 ELSE 0 END)
                        as tier1_mention_count,
                    GROUP_CONCAT(DISTINCT pa.source_name) as sources,
                    'Press coverage this fortnight' as signal_categories,
                    NULL as primary_story_type,
                    'Mentioned across ' || COUNT(*) ||
                    ' article(s) in ' || COUNT(DISTINCT pa.source_name) ||
                    ' publication(s) over the past two weeks.'
                        as intelligence_summary,
                    '[]' as citations,
                    MAX(pa.article_title) as top_headline,
                    MAX(pa.article_url) as top_url,
                    MAX(pa.source_name) as top_source,
                    0 as momentum_score,
                    0 as spotify_growth,
                    NULL as follower_count,
                    1 as is_new_discovery,
                    'fallback' as data_source
                FROM press_articles pa
                WHERE pa.published_at >= datetime('now','-14 days')
                AND pa.artists_mentioned IS NOT NULL
                AND pa.artists_mentioned != ''
                GROUP BY pa.artists_mentioned
                HAVING COUNT(*) >= 1
                ORDER BY tier1_mention_count DESC, mention_count DESC
                LIMIT ?
            ''', (limit - len(results),)).fetchall()

            for r in fallback:
                item = dict(r)
                item['citations'] = []
                results.append(item)

        return results
    finally:
        conn.close()


# ── Press Articles ────────────────────────────────────────────────────────────

@app.get("/press-articles")
def press_articles(limit: int = 24, offset: int = 0, filter: str = "all"):
    """filter options: all, releases, breaking"""
    filter_clause = ""
    if filter == "releases":
        filter_clause = """AND (
            LOWER(article_title) LIKE '%new album%' OR
            LOWER(article_title) LIKE '%new single%' OR
            LOWER(article_title) LIKE '%new ep%' OR
            LOWER(article_title) LIKE '%out now%' OR
            LOWER(article_title) LIKE '%debut%' OR
            LOWER(article_title) LIKE '%drops%' OR
            LOWER(article_summary) LIKE '%new album%' OR
            LOWER(article_summary) LIKE '%new single%' OR
            LOWER(article_summary) LIKE '%released%'
        )"""
    elif filter == "breaking":
        filter_clause = """AND (
            LOWER(article_title) LIKE '%one to watch%' OR
            LOWER(article_title) LIKE '%best new%' OR
            LOWER(article_title) LIKE '%emerging%' OR
            LOWER(article_title) LIKE '%introducing%' OR
            LOWER(article_title) LIKE '%rising%' OR
            LOWER(article_title) LIKE '%breakthrough%' OR
            LOWER(article_summary) LIKE '%emerging%' OR
            LOWER(article_summary) LIKE '%one to watch%'
        )"""

    conn = get_connection()
    try:
        result = conn.execute(f'''
            SELECT
                source_name, source_tier, source_weight,
                article_title, article_url,
                article_summary,
                published_at,
                artists_mentioned,
                COALESCE(recency_weight, source_weight, 0.5) as recency_weight
            FROM press_articles
            WHERE published_at >= datetime('now','-14 days')
            AND article_url IS NOT NULL
            AND article_title IS NOT NULL
            {filter_clause}
            ORDER BY recency_weight DESC, published_at DESC
            LIMIT {int(limit)} OFFSET {int(offset)}
        ''').fetchall()
        return [dict(r) for r in result]
    finally:
        conn.close()


# ── Discovery ─────────────────────────────────────────────────────────────────

@app.get("/discovery/artists")
def discovery_artists(limit: int = 30):
    conn = get_connection()
    try:
        result = conn.execute('''
            SELECT
                a.id, a.name, a.source,
                COALESCE(a.source_playlist, a.source) as source_detail,
                a.added_at,
                s.follower_count, s.popularity_score,
                s.top_track_name,
                COALESCE(wm.momentum_score, 0) as momentum_score,
                COALESCE(wm.spotify_growth_pct, 0) as spotify_growth,
                COALESCE(wm.breakout_flag, 0) as breakout_flag,
                atw.intelligence_summary,
                atw.signal_categories,
                atw.sources as press_sources,
                COALESCE(atw.mention_count, 0) as press_mentions,
                COALESCE(atw.tier1_mention_count, 0) as tier1_press_mentions,
                atw.top_headline,
                atw.top_url,
                atw.top_source,
                ch.chart_name,
                ch.chart_position,
                ch.is_new_entry as chart_new_entry,
                ch.track_title as chart_track
            FROM artists a
            LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
                AND s.id = (SELECT id FROM spotify_snapshots
                             WHERE artist_id = a.id AND follower_count > 0
                             ORDER BY fetched_at DESC LIMIT 1)
            LEFT JOIN weekly_momentum wm ON wm.artist_id = a.id
                AND wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
            LEFT JOIN artists_to_watch atw
                ON LOWER(atw.artist_name) = LOWER(a.name)
                AND atw.week_start = (SELECT MAX(week_start) FROM artists_to_watch)
            LEFT JOIN chart_history ch
                ON LOWER(ch.artist_name) = LOWER(a.name)
                AND ch.chart_date = (SELECT MAX(chart_date) FROM chart_history
                                      WHERE LOWER(artist_name) = LOWER(a.name))
            WHERE a.source IN ('editorial_discovery','chart_entrant','press_mention')
            AND a.is_active = 1
            ORDER BY
                COALESCE(atw.tier1_mention_count, 0) DESC,
                CASE ch.is_new_entry WHEN 1 THEN 0 ELSE 1 END,
                COALESCE(wm.momentum_score, 0) DESC,
                a.added_at DESC
            LIMIT ?
        ''', (limit,)).fetchall()
        return [dict(r) for r in result]
    finally:
        conn.close()


@app.get("/discovery/chart-entrants")
def chart_entrants():
    return rows('''
        SELECT
            ch.artist_name, ch.chart_name, ch.market,
            ch.chart_position, ch.track_title,
            ch.last_week_position, ch.weeks_on_chart,
            ch.is_new_entry, ch.chart_date,
            a.id as artist_id,
            s.follower_count, s.popularity_score,
            (SELECT COUNT(*) FROM press_articles pa
             WHERE pa.artists_mentioned LIKE '%'||ch.artist_name||'%'
             AND pa.published_at >= datetime('now','-14 days')
            ) as press_mentions
        FROM chart_history ch
        LEFT JOIN artists a ON LOWER(a.name) = LOWER(ch.artist_name)
        LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
            AND s.id = (SELECT id FROM spotify_snapshots
                        WHERE artist_id = a.id AND follower_count > 0
                        ORDER BY fetched_at DESC LIMIT 1)
        WHERE ch.is_new_entry = 1
        AND ch.chart_date >= date('now','-7 days')
        ORDER BY ch.chart_date DESC, ch.chart_position ASC
    ''')


@app.get("/discovery/playlist-finds")
def playlist_finds():
    return rows('''
        SELECT
            a.name as artist_name, a.source_playlist, a.added_at,
            COALESCE(wm.momentum_score, 0) as momentum_score,
            COALESCE(wm.spotify_growth_pct, 0) as spotify_growth_pct,
            s.follower_count, s.popularity_score
        FROM artists a
        LEFT JOIN weekly_momentum wm ON wm.artist_id = a.id
            AND wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
        LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
            AND s.id = (SELECT id FROM spotify_snapshots
                        WHERE artist_id = a.id AND follower_count > 0
                        ORDER BY fetched_at DESC LIMIT 1)
        WHERE a.source = 'editorial_discovery' AND a.is_active = 1
        ORDER BY COALESCE(wm.momentum_score, 0) DESC, a.added_at DESC
        LIMIT 50
    ''')


# ── Charts ────────────────────────────────────────────────────────────────────

@app.get("/charts/current")
def charts_current(chart: str = "UK Singles Top 40", limit: int = 40):
    conn = get_connection()
    try:
        latest = conn.execute(
            "SELECT MAX(chart_date) FROM chart_history WHERE chart_name = ?",
            (chart,)
        ).fetchone()[0]
        if not latest:
            return {"chart_name": chart, "chart_date": None, "entries": []}
        entries = conn.execute('''
            SELECT
                ch.chart_position,
                ch.artist_name,
                ch.track_title,
                ch.last_week_position,
                ch.weeks_on_chart,
                ch.is_new_entry,
                ch.chart_date,
                CASE
                    WHEN ch.last_week_position IS NOT NULL AND ch.last_week_position > 0
                    THEN (ch.last_week_position - ch.chart_position)
                    ELSE NULL
                END as position_change,
                s.follower_count,
                s.popularity_score,
                (SELECT COUNT(*) FROM press_articles pa
                 WHERE pa.artists_mentioned LIKE '%'||ch.artist_name||'%'
                 AND pa.published_at >= datetime('now','-14 days')
                ) as press_mentions
            FROM chart_history ch
            LEFT JOIN artists a ON LOWER(a.name) = LOWER(ch.artist_name)
            LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
                AND s.id = (SELECT id FROM spotify_snapshots
                             WHERE artist_id = a.id AND follower_count > 0
                             ORDER BY fetched_at DESC LIMIT 1)
            WHERE ch.chart_name = ? AND ch.chart_date = ?
            ORDER BY ch.chart_position ASC
            LIMIT ?
        ''', (chart, latest, limit)).fetchall()
        return {"chart_name": chart, "chart_date": latest,
                "entries": [dict(r) for r in entries]}
    finally:
        conn.close()


@app.get("/charts/available")
def charts_available():
    return rows('''
        SELECT chart_name, market,
               MAX(chart_date) as latest_date,
               COUNT(*) as total_entries,
               SUM(CASE WHEN is_new_entry=1 THEN 1 ELSE 0 END) as new_entries
        FROM chart_history
        GROUP BY chart_name, market
        ORDER BY latest_date DESC
    ''')


# ── Artist Tracking ───────────────────────────────────────────────────────────

@app.post("/artists/track")
def track_artist(data: dict):
    name   = (data.get("name") or "").strip()
    handle = (data.get("instagram_handle") or "").strip().lstrip("@")
    if not name:
        return {"success": False, "error": "Artist name required"}

    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name)=LOWER(?)", (name,)
        ).fetchone()
        if existing:
            artist_id = existing["id"]
            if handle:
                conn.execute(
                    "UPDATE artists SET instagram_handle=? WHERE id=?",
                    (handle, artist_id))
                conn.commit()
        else:
            conn.execute('''
                INSERT INTO artists
                (name, instagram_handle, source, is_active, added_at)
                VALUES (?,?,'subscriber',1,datetime('now'))
            ''', (name, handle or None))
            conn.commit()
            artist_id = conn.execute(
                "SELECT id FROM artists WHERE LOWER(name)=LOWER(?)",
                (name,)).fetchone()["id"]

        # Attempt live Spotify lookup
        spotify_data = None
        try:
            from pipeline.ingest.spotify_ingest import (
                get_spotify_client, search_artist_id, fetch_artist_snapshot)
            sp  = get_spotify_client()
            sid = search_artist_id(sp, name)
            if sid:
                conn.execute(
                    "UPDATE artists SET spotify_id=? WHERE id=?",
                    (sid, artist_id))
                conn.commit()
                snap = fetch_artist_snapshot(sp, sid, name)
                if snap.get('follower_count'):
                    conn.execute('''
                        INSERT INTO spotify_snapshots
                        (artist_id, fetched_at, follower_count,
                         popularity_score, top_track_name,
                         top_track_popularity, data_quality)
                        VALUES (?,datetime('now'),?,?,?,?,?)
                    ''', (artist_id, snap['follower_count'],
                          snap['popularity_score'],
                          snap.get('top_track_name'),
                          snap.get('top_track_popularity'),
                          snap.get('data_quality', 'verified')))
                    conn.commit()
                    spotify_data = snap
        except Exception as e:
            print(f"Spotify lookup failed: {e}")

        return {
            "success":           True,
            "artist_id":         artist_id,
            "artist_name":       name,
            "instagram_handle":  handle,
            "spotify":           spotify_data,
            "message":           f"Now tracking {name}."
        }
    finally:
        conn.close()


@app.get("/artists/tracked")
def tracked_artists():
    conn = get_connection()
    try:
        result = conn.execute('''
            SELECT
                a.id, a.name, a.instagram_handle, a.source, a.added_at,
                s.follower_count as spotify_followers,
                s.popularity_score, s.top_track_name,
                s.fetched_at as spotify_checked,
                prev.follower_count as prev_followers,
                COALESCE(wm.momentum_score, 0) as momentum_score,
                COALESCE(wm.spotify_growth_pct, 0) as growth_pct,
                COALESCE(wm.breakout_flag, 0) as breakout_flag,
                (SELECT COUNT(*) FROM spotify_snapshots
                 WHERE artist_id = a.id) as weeks_tracked,
                (SELECT COUNT(*) FROM press_articles pa
                 WHERE pa.artists_mentioned LIKE '%'||a.name||'%'
                 AND pa.published_at >= datetime('now','-14 days')
                ) as press_this_fortnight,
                ig.follower_count as ig_followers,
                ig.engagement_rate,
                ig.rate_limited as ig_rate_limited,
                ch.chart_name, ch.chart_position,
                ch.is_new_entry as chart_new_this_week,
                (SELECT GROUP_CONCAT(playlist_name, ', ')
                 FROM playlist_appearances
                 WHERE artist_id = a.id AND is_new_this_week = 1
                ) as new_playlists
            FROM artists a
            LEFT JOIN spotify_snapshots s ON s.artist_id = a.id
                AND s.id = (SELECT id FROM spotify_snapshots
                             WHERE artist_id = a.id AND follower_count > 0
                             ORDER BY fetched_at DESC LIMIT 1)
            LEFT JOIN spotify_snapshots prev ON prev.artist_id = a.id
                AND prev.id = (SELECT id FROM spotify_snapshots
                                WHERE artist_id = a.id AND follower_count > 0
                                ORDER BY fetched_at DESC LIMIT 1 OFFSET 1)
            LEFT JOIN weekly_momentum wm ON wm.artist_id = a.id
                AND wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
            LEFT JOIN instagram_snapshots ig ON ig.artist_id = a.id
                AND ig.id = (SELECT id FROM instagram_snapshots
                              WHERE artist_id = a.id
                              ORDER BY fetched_at DESC LIMIT 1)
            LEFT JOIN chart_history ch
                ON LOWER(ch.artist_name) = LOWER(a.name)
                AND ch.chart_date = (SELECT MAX(chart_date) FROM chart_history
                                      WHERE LOWER(artist_name) = LOWER(a.name))
            WHERE a.is_active = 1 AND a.source = 'subscriber'
            ORDER BY a.added_at DESC
        ''').fetchall()

        output = []
        for r in result:
            item = dict(r)
            curr = item.get('spotify_followers') or 0
            prev = item.get('prev_followers') or 0
            if curr and prev and prev > 0:
                item['follower_change']     = curr - prev
                item['follower_change_pct'] = round((curr - prev) / prev * 100, 2)
            else:
                item['follower_change']     = None
                item['follower_change_pct'] = None
            output.append(item)
        return output
    finally:
        conn.close()


@app.delete("/artists/{artist_id}/untrack")
def untrack(artist_id: int):
    conn = get_connection()
    conn.execute("UPDATE artists SET is_active=0 WHERE id=?", (artist_id,))
    conn.commit()
    conn.close()
    return {"success": True}


# ── Legacy subscribe endpoints (kept for compatibility) ───────────────────────

@app.post("/subscribe")
def subscribe(data: dict):
    import uuid, hashlib
    email   = data.get("email", "").strip().lower()
    artists = data.get("artists", [])
    if not email or "@" not in email:
        return {"success": False, "error": "Invalid email"}

    conn = get_connection()
    conn.execute("INSERT OR IGNORE INTO subscribers (email) VALUES (?)", (email,))
    conn.commit()
    sub    = conn.execute("SELECT id FROM subscribers WHERE email=?", (email,)).fetchone()
    sub_id = sub["id"]

    added = []
    for artist in artists:
        name = (artist.strip() if isinstance(artist, str)
                else artist.get("name", "").strip())
        if not name:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO artists (name, source) VALUES (?,'subscriber')",
            (name,))
        conn.commit()
        row = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()
        if row:
            conn.execute(
                "INSERT OR IGNORE INTO subscriber_artists (subscriber_id, artist_id) VALUES (?,?)",
                (sub_id, row["id"]))
            added.append(name)
    conn.commit()

    token = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO unsubscribe_tokens (subscriber_id, token) VALUES (?,?)",
        (sub_id, token))
    conn.commit()
    conn.close()
    return {"success": True, "message": f"Subscribed. Tracking {len(added)} artists.",
            "artists_added": added, "token": token}


@app.get("/subscribers/{email}/artists")
def get_subscriber_artists(email: str):
    return rows('''
        SELECT a.id, a.name, a.instagram_handle, sa.added_at, sa.is_active
        FROM subscriber_artists sa
        JOIN artists a ON a.id = sa.artist_id
        JOIN subscribers s ON s.id = sa.subscriber_id
        WHERE LOWER(s.email) = LOWER(?) AND sa.is_active = 1
    ''', (email,))


@app.post("/artists/remove")
def remove_artist(data: dict):
    email     = data.get("email", "")
    artist_id = data.get("artist_id")
    conn = get_connection()
    sub = conn.execute(
        "SELECT id FROM subscribers WHERE LOWER(email)=LOWER(?)", (email,)).fetchone()
    if sub:
        conn.execute(
            "UPDATE subscriber_artists SET is_active=0 WHERE subscriber_id=? AND artist_id=?",
            (sub["id"], artist_id))
        conn.commit()
    conn.close()
    return {"success": True}
