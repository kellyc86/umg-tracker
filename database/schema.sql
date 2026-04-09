-- UMG Artist Intelligence Platform — SQLite Schema
-- Append-only staging layer. Nothing is ever overwritten.
-- Every row is timestamped. Null is not zero.

CREATE TABLE IF NOT EXISTS artists (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT    NOT NULL UNIQUE,
    spotify_id       TEXT,
    instagram_handle TEXT,
    source           TEXT    DEFAULT 'subscriber',
    added_at         TEXT    DEFAULT (datetime('now')),
    is_active        INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS spotify_snapshots (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id             INTEGER NOT NULL REFERENCES artists(id),
    fetched_at            TEXT    NOT NULL DEFAULT (datetime('now')),
    monthly_listeners     INTEGER,
    follower_count        INTEGER,
    popularity_score      INTEGER,
    top_track_name        TEXT,
    top_track_popularity  INTEGER,
    data_source           TEXT    DEFAULT 'live_api',
    data_quality          TEXT    DEFAULT 'ok'
);

CREATE TABLE IF NOT EXISTS instagram_snapshots (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id             INTEGER NOT NULL REFERENCES artists(id),
    fetched_at            TEXT    NOT NULL DEFAULT (datetime('now')),
    follower_count        INTEGER,
    following_count       INTEGER,
    post_count            INTEGER,
    latest_post_likes     INTEGER,
    latest_post_comments  INTEGER,
    engagement_rate       REAL,
    latest_post_url       TEXT,
    latest_post_caption   TEXT,
    rate_limited          INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS news_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id       INTEGER NOT NULL REFERENCES artists(id),
    fetched_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    region          TEXT    NOT NULL,
    article_count   INTEGER DEFAULT 0,
    top_headline    TEXT,
    top_article_url TEXT,
    top_source      TEXT
);

-- press_articles: ALL articles from 16 publications, 14-day window
-- Event time (published_at), not processing time (fetched_at)
-- Kleppmann Chapter 11 principle
CREATE TABLE IF NOT EXISTS press_articles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    source_name      TEXT    NOT NULL,
    source_tier      INTEGER,
    source_weight    REAL,
    region           TEXT,
    article_title    TEXT    NOT NULL,
    article_url      TEXT    NOT NULL UNIQUE,
    article_summary  TEXT,
    published_at     TEXT,
    recency_weight   REAL,
    artists_mentioned TEXT
);

CREATE INDEX IF NOT EXISTS idx_press_articles_published
ON press_articles(published_at DESC);

CREATE INDEX IF NOT EXISTS idx_press_articles_recency
ON press_articles(recency_weight DESC, published_at DESC);

CREATE INDEX IF NOT EXISTS idx_press_articles_source
ON press_articles(source_name, published_at);

CREATE TABLE IF NOT EXISTS press_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id       INTEGER NOT NULL REFERENCES artists(id),
    fetched_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    source_name     TEXT    NOT NULL,
    source_tier     INTEGER,
    source_weight   REAL,
    region          TEXT,
    article_title   TEXT,
    article_url     TEXT,
    article_summary TEXT,
    published_at    TEXT
);

CREATE TABLE IF NOT EXISTS press_weekly_summary (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id      INTEGER NOT NULL REFERENCES artists(id),
    week_start     TEXT    NOT NULL,
    total_mentions INTEGER DEFAULT 0,
    press_score    REAL    DEFAULT 0.0,
    tier1_mentions INTEGER DEFAULT 0,
    top_source     TEXT,
    top_headline   TEXT,
    top_url        TEXT,
    UNIQUE(artist_id, week_start)
);

CREATE TABLE IF NOT EXISTS artists_to_watch (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start     TEXT    NOT NULL,
    artist_id      INTEGER NOT NULL REFERENCES artists(id),
    compound_score REAL,
    spotify_growth REAL,
    press_score    REAL,
    instagram_eng  REAL,
    reason         TEXT,
    top_source     TEXT,
    top_headline   TEXT,
    top_url        TEXT,
    UNIQUE(artist_id, week_start)
);

CREATE TABLE IF NOT EXISTS chart_history (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id           INTEGER REFERENCES artists(id),
    artist_name         TEXT    NOT NULL,
    chart_name          TEXT    NOT NULL,
    market              TEXT    NOT NULL,
    chart_position      INTEGER NOT NULL,
    last_week_position  INTEGER,
    weeks_on_chart      INTEGER,
    track_title         TEXT,
    is_new_entry        INTEGER DEFAULT 0,
    chart_date          TEXT    NOT NULL,
    fetched_at          TEXT    DEFAULT (datetime('now')),
    UNIQUE(artist_name, chart_name, chart_date)
);

CREATE INDEX IF NOT EXISTS idx_chart_history_artist
ON chart_history(artist_name, chart_name, chart_date);

CREATE INDEX IF NOT EXISTS idx_chart_new_entries
ON chart_history(is_new_entry, chart_date);

CREATE TABLE IF NOT EXISTS weekly_momentum (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id            INTEGER NOT NULL REFERENCES artists(id),
    week_start           TEXT    NOT NULL,
    spotify_growth_pct   REAL,
    instagram_engagement REAL,
    news_article_count   INTEGER,
    momentum_score       REAL,
    breakout_flag        INTEGER DEFAULT 0,
    listeners_this_week  INTEGER,
    listeners_last_week  INTEGER,
    follower_change_abs  INTEGER,
    follower_change_pct  REAL,
    popularity_change    INTEGER,
    snapshots_available  INTEGER,
    UNIQUE(artist_id, week_start)
);

-- Playlist appearances: discrete event when an editor adds an artist
CREATE TABLE IF NOT EXISTS playlist_appearances (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_id        INTEGER NOT NULL REFERENCES artists(id),
    playlist_id      TEXT    NOT NULL,
    playlist_name    TEXT    NOT NULL,
    playlist_type    TEXT    NOT NULL DEFAULT 'editorial',
    first_detected   TEXT    NOT NULL,
    last_confirmed   TEXT    NOT NULL,
    is_new_this_week INTEGER DEFAULT 0,
    UNIQUE(artist_id, playlist_id)
);

CREATE TABLE IF NOT EXISTS subscribers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT    NOT NULL UNIQUE,
    subscribed_at TEXT    DEFAULT (datetime('now')),
    email_active  INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS subscriber_artists (
    subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
    artist_id     INTEGER NOT NULL REFERENCES artists(id),
    added_at      TEXT    DEFAULT (datetime('now')),
    PRIMARY KEY (subscriber_id, artist_id)
);

CREATE TABLE IF NOT EXISTS email_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
    sent_at       TEXT    DEFAULT (datetime('now')),
    email_type    TEXT    NOT NULL,
    status        TEXT    DEFAULT 'sent'
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at            TEXT    NOT NULL,
    completed_at          TEXT,
    mode                  TEXT    NOT NULL,
    artists_processed     INTEGER DEFAULT 0,
    spotify_success       INTEGER DEFAULT 0,
    instagram_success     INTEGER DEFAULT 0,
    articles_collected    INTEGER DEFAULT 0,
    chart_entries_stored  INTEGER DEFAULT 0,
    new_chart_entrants    INTEGER DEFAULT 0,
    emails_sent           INTEGER DEFAULT 0,
    errors_count          INTEGER DEFAULT 0,
    status                TEXT    DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS pipeline_validation_failures (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    failed_at   TEXT    DEFAULT (datetime('now')),
    source      TEXT    NOT NULL,
    artist_name TEXT,
    reason      TEXT    NOT NULL,
    raw_value   TEXT
);
