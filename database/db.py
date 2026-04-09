"""
database/db.py - Database connection and helper functions.
All database operations go through this module.
"""
import sqlite3
import os

# Get the project root directory (one level up from database/)
_THIS_DIR  = os.path.dirname(os.path.abspath(__file__))
BASE_DIR   = os.path.dirname(_THIS_DIR)
DB_PATH    = os.path.join(_THIS_DIR, "staging.db")


def get_connection():
    """Get a connection to the SQLite database."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialise_database():
    """Initialize the database schema and run any pending migrations."""
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(schema_path, "r") as f:
        schema_sql = f.read()
    conn = get_connection()
    conn.executescript(schema_sql)
    conn.commit()

    # Migrations: add columns that may not exist in older databases
    _run_migrations(conn)

    conn.close()
    print("[OK] Database initialised")


def _run_migrations(conn):
    """
    Safe schema migrations using try/except.
    SQLite does not support ALTER TABLE IF NOT EXISTS.
    """
    migrations = [
        ("ALTER TABLE artists ADD COLUMN source TEXT DEFAULT 'subscriber'",
         "artists.source"),
        ("ALTER TABLE artists ADD COLUMN source_playlist TEXT",
         "artists.source_playlist"),
        ("ALTER TABLE instagram_snapshots ADD COLUMN rate_limited INTEGER DEFAULT 0",
         "instagram_snapshots.rate_limited"),
        ("ALTER TABLE spotify_snapshots ADD COLUMN data_quality TEXT DEFAULT 'ok'",
         "spotify_snapshots.data_quality"),
        ("ALTER TABLE subscriber_artists ADD COLUMN is_active INTEGER DEFAULT 1",
         "subscriber_artists.is_active"),
        ("ALTER TABLE artists_to_watch ADD COLUMN artist_name TEXT",
         "artists_to_watch.artist_name"),
        ("ALTER TABLE artists_to_watch ADD COLUMN mention_count INTEGER DEFAULT 0",
         "artists_to_watch.mention_count"),
        ("ALTER TABLE artists_to_watch ADD COLUMN tier1_mention_count INTEGER DEFAULT 0",
         "artists_to_watch.tier1_mention_count"),
        ("ALTER TABLE artists_to_watch ADD COLUMN sources TEXT",
         "artists_to_watch.sources"),
        ("ALTER TABLE artists_to_watch ADD COLUMN signal_categories TEXT",
         "artists_to_watch.signal_categories"),
        ("ALTER TABLE artists_to_watch ADD COLUMN intelligence_summary TEXT",
         "artists_to_watch.intelligence_summary"),
        ("ALTER TABLE artists_to_watch ADD COLUMN citations TEXT",
         "artists_to_watch.citations"),
        ("ALTER TABLE artists_to_watch ADD COLUMN is_new_discovery INTEGER DEFAULT 0",
         "artists_to_watch.is_new_discovery"),
        ("ALTER TABLE artists_to_watch ADD COLUMN momentum_score REAL DEFAULT 0",
         "artists_to_watch.momentum_score"),
        ("ALTER TABLE artists_to_watch ADD COLUMN follower_count INTEGER DEFAULT 0",
         "artists_to_watch.follower_count"),
        ("ALTER TABLE weekly_momentum ADD COLUMN follower_change_abs INTEGER",
         "weekly_momentum.follower_change_abs"),
        ("ALTER TABLE weekly_momentum ADD COLUMN follower_change_pct REAL",
         "weekly_momentum.follower_change_pct"),
        ("ALTER TABLE weekly_momentum ADD COLUMN popularity_change INTEGER",
         "weekly_momentum.popularity_change"),
        ("ALTER TABLE weekly_momentum ADD COLUMN snapshots_available INTEGER",
         "weekly_momentum.snapshots_available"),
        ("""CREATE TABLE IF NOT EXISTS playlist_appearances (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               artist_id        INTEGER NOT NULL REFERENCES artists(id),
               playlist_id      TEXT    NOT NULL,
               playlist_name    TEXT    NOT NULL,
               playlist_type    TEXT    NOT NULL DEFAULT 'editorial',
               first_detected   TEXT    NOT NULL,
               last_confirmed   TEXT    NOT NULL,
               is_new_this_week INTEGER DEFAULT 0,
               UNIQUE(artist_id, playlist_id)
           )""",
         "playlist_appearances table"),
        ("""CREATE TABLE IF NOT EXISTS unsubscribe_tokens (
               id            INTEGER PRIMARY KEY AUTOINCREMENT,
               subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
               token         TEXT    NOT NULL UNIQUE,
               created_at    TEXT    DEFAULT (datetime('now'))
           )""",
         "unsubscribe_tokens table"),
        ("ALTER TABLE press_articles ADD COLUMN full_text TEXT",
         "press_articles.full_text"),
        ("ALTER TABLE artists_to_watch ADD COLUMN primary_story_type TEXT",
         "artists_to_watch.primary_story_type"),
    ]
    for sql, description in migrations:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            pass  # Column already exists — expected on re-runs


def add_artist(name, spotify_id=None, instagram_handle=None, source='subscriber'):
    """Add a new artist to the database."""
    conn = get_connection()
    try:
        conn.execute(
            """INSERT OR IGNORE INTO artists
               (name, spotify_id, instagram_handle, source)
               VALUES (?, ?, ?, ?)""",
            (name, spotify_id, instagram_handle, source)
        )
        conn.commit()
        row = conn.execute("SELECT id FROM artists WHERE name = ?", (name,)).fetchone()
        return row["id"]
    finally:
        conn.close()


def add_subscriber(email):
    """Add a new subscriber to the database."""
    conn = get_connection()
    try:
        conn.execute("INSERT OR IGNORE INTO subscribers (email) VALUES (?)", (email,))
        conn.commit()
        row = conn.execute("SELECT id FROM subscribers WHERE email = ?", (email,)).fetchone()
        return row["id"]
    finally:
        conn.close()


def link_subscriber_to_artist(subscriber_id, artist_id):
    """Link a subscriber to an artist for tracking."""
    conn = get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO subscriber_artists (subscriber_id, artist_id) VALUES (?, ?)",
        (subscriber_id, artist_id)
    )
    conn.commit()
    conn.close()


def get_all_active_artists():
    """Get all active artists."""
    conn = get_connection()
    rows = conn.execute("SELECT * FROM artists WHERE is_active = 1").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_active_subscribers():
    """Get all active subscribers."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM subscribers WHERE email_active = 1"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_subscriber_artists(subscriber_id):
    """Get all artists a subscriber is following."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT a.* FROM artists a
           JOIN subscriber_artists sa ON a.id = sa.artist_id
           WHERE sa.subscriber_id = ?""",
        (subscriber_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def toggle_subscriber_email(email, active):
    """Toggle email notifications for a subscriber."""
    conn = get_connection()
    conn.execute(
        "UPDATE subscribers SET email_active = ? WHERE email = ?",
        (1 if active else 0, email)
    )
    conn.commit()
    conn.close()
