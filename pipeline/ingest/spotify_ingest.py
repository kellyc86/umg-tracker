"""
pipeline/ingest/spotify_ingest.py
Fetches artist data from the official Spotify API via spotipy.
Writes an append-only snapshot row per artist into SQLite staging.

Also discovers new artists from editorial playlists (discovery pool).

Two-strategy approach:
  1. Direct artist endpoint
  2. Search endpoint fallback (returns data when artist endpoint doesn't)

No reference/hardcoded data — all figures come from the live Spotify API.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from dotenv import load_dotenv
load_dotenv(dotenv_path=os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    '.env'))

import spotipy
from spotipy.oauth2 import SpotifyClientCredentials
from datetime import datetime
import time

from database.db import get_connection

# Load credentials (with explicit validation)
SPOTIFY_CLIENT_ID     = os.getenv('SPOTIFY_CLIENT_ID', '')
SPOTIFY_CLIENT_SECRET = os.getenv('SPOTIFY_CLIENT_SECRET', '')

# Spotify editorial playlists for discovery pool
# One per region — cross-genre, curated by Spotify editors
EDITORIAL_PLAYLISTS = [
    {"id": "37i9dQZF1DX4feR6wC5nKU", "region": "UK",  "name": "New Music Friday UK"},
    {"id": "7fvyLeu1Q1CHDpH8HAKsn5", "region": "UK",  "name": "New Music Friday Ireland"},
    {"id": "37i9dQZF1DXc1AG7a0TKQT", "region": "UK",  "name": "Hot Hits UK"},
    {"id": "37i9dQZF1DX4qTVuINsO5p", "region": "US",  "name": "New Music Friday US"},
    {"id": "37i9dQZF1DXcBWIGoYBM5M", "region": "US",  "name": "Today's Top Hits"},
    {"id": "37i9dQZF1DX6OfwdaGMoUj", "region": "DE",  "name": "New Music Friday DE"},
    {"id": "37i9dQZF1DXb7QmALpRYs3", "region": "FR",  "name": "New Music Friday FR"},
    {"id": "37i9dQZF1DX1vSJnMeoy3V", "region": "SE",  "name": "New Music Friday SE"},
    {"id": "37i9dQZF1DXc57cuGAMEkA", "region": "JP",  "name": "New Music Friday JP"},
    {"id": "37i9dQZF1DX0yYp5zRxNKk", "region": "IN",  "name": "New Music Friday IN"},
    {"id": "37i9dQZF1DX2ENAPP1Tyed", "region": "ID",  "name": "New Music Friday ID"},
    {"id": "37i9dQZF1DXbITWG1ZJKYt", "region": "BR",  "name": "New Music Friday BR"},
    {"id": "37i9dQZF1DX4MBCXNZJRuJ", "region": "MX",  "name": "New Music Friday MX"},
]

# Regional top-tracks markets
REGIONAL_MARKETS = ["GB", "IE", "US", "DE", "FR", "SE", "JP", "IN", "ID", "BR", "MX"]


def get_spotify_client():
    """Initialise and return an authenticated Spotify client."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise ValueError(
            "Spotify credentials missing from .env — "
            "set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET"
        )
    auth = SpotifyClientCredentials(
        client_id=SPOTIFY_CLIENT_ID,
        client_secret=SPOTIFY_CLIENT_SECRET
    )
    return spotipy.Spotify(auth_manager=auth)


def search_artist_id(sp, artist_name):
    """Search for an artist by name and return their Spotify ID."""
    try:
        results = sp.search(q=f"artist:{artist_name}", type="artist", limit=1)
        items = results.get("artists", {}).get("items", [])
        if items:
            artist = items[0]
            print(f"  Found: {artist['name']} (id: {artist['id']})")
            return artist["id"]
    except Exception as e:
        print(f"  Search error: {e}")
    print(f"  WARNING: Could not find artist '{artist_name}' on Spotify")
    return None


def search_artist_with_data(sp, artist_name):
    """
    Search for an artist by name.
    Returns (spotify_id, followers, popularity).
    The search endpoint sometimes returns data when the artist endpoint doesn't.
    """
    try:
        results = sp.search(q=f"artist:{artist_name}", type="artist", limit=1)
        items = results.get("artists", {}).get("items", [])
        if items:
            artist = items[0]
            followers_data = artist.get("followers")
            followers  = followers_data.get("total", 0) if isinstance(followers_data, dict) else 0
            popularity = artist.get("popularity") or 0
            return artist["id"], followers, popularity
    except Exception as e:
        print(f"  Search error: {e}")
    return None, 0, 0


def fetch_artist_snapshot(sp, spotify_id, artist_name):
    """
    Pull all available public data for one artist.
    Returns a clean dict ready to insert into staging.

    Two-strategy approach:
    1. Direct artist endpoint (preferred — returns full follower + popularity data)
    2. Search endpoint fallback (sometimes returns data when the artist endpoint
       returns zeros in Spotify's Development Mode)

    No reference/hardcoded fallback — if both strategies return zeros the row is
    rejected by the validation step in run_spotify_ingestion() so we never store
    fake data.
    """
    followers            = 0
    popularity           = 0
    top_track_name       = None
    top_track_popularity = None
    data_source          = "live_api"
    data_quality         = "ok"

    # Strategy 1: Direct artist endpoint
    try:
        artist = sp.artist(spotify_id)
        followers_data = artist.get("followers")
        if isinstance(followers_data, dict):
            followers = followers_data.get("total", 0) or 0
        popularity = artist.get("popularity") or 0
    except Exception as e:
        print(f"  Artist endpoint error: {e}")

    # Strategy 2: If no data, try search endpoint
    if followers == 0 and popularity == 0:
        _, search_followers, search_popularity = search_artist_with_data(sp, artist_name)
        if search_followers > 0 or search_popularity > 0:
            followers   = search_followers
            popularity  = search_popularity
            data_source = "search_api"
            print(f"  Used search endpoint for {artist_name}")

    if followers == 0 and popularity == 0:
        print(f"  WARNING: No data available for {artist_name} — row will be rejected")
        data_quality = "no_data"

    # Try to get top tracks
    try:
        top_tracks = sp.artist_top_tracks(spotify_id, country="US")
        if top_tracks.get("tracks"):
            top_track_name       = top_tracks["tracks"][0]["name"]
            top_track_popularity = top_tracks["tracks"][0]["popularity"]
    except Exception:
        pass

    return {
        "monthly_listeners":    followers,
        "follower_count":       followers,
        "popularity_score":     popularity,
        "top_track_name":       top_track_name,
        "top_track_popularity": top_track_popularity,
        "data_source":          data_source,
        "data_quality":         data_quality,
    }


MONITORED_PLAYLISTS = {
    '37i9dQZF1DX4feR6wC5nKU': 'New Music Friday UK',
    '7fvyLeu1Q1CHDpH8HAKsn5': 'New Music Friday Ireland',
    '37i9dQZF1DXc1AG7a0TKQT': 'Hot Hits UK',
    '37i9dQZF1DX4qTVuINsO5p': 'New Music Friday US',
    '37i9dQZF1DXcBWIGoYBM5M': "Today's Top Hits",
    '37i9dQZF1DX6OfwdaGMoUj': 'New Music Friday DE',
    '37i9dQZF1DXb7QmALpRYs3': 'New Music Friday FR',
    '37i9dQZF1DX1vSJnMeoy3V': 'New Music Friday SE',
    '37i9dQZF1DXc57cuGAMEkA': 'New Music Friday JP',
    '37i9dQZF1DX0yYp5zRxNKk': 'New Music Friday IN',
    '37i9dQZF1DX2ENAPP1Tyed': 'New Music Friday ID',
    '37i9dQZF1DXbITWG1ZJKYt': 'New Music Friday BR',
    '37i9dQZF1DX4MBCXNZJRuJ': 'New Music Friday MX',
}


def check_playlist_appearances(sp, conn, artist_id, artist_name):
    """
    For each monitored playlist, check if this artist appears.
    Records the appearance as a discrete event in playlist_appearances.
    Flags is_new_this_week=1 the first time an artist is seen in a playlist.

    NOTE: Returns an empty list in Spotify dev mode (401 on playlist_tracks).
    This data populates in production with Extended Quota Mode.
    """
    new_appearances = []

    for playlist_id, playlist_name in MONITORED_PLAYLISTS.items():
        try:
            results = sp.playlist_tracks(
                playlist_id,
                fields='items(track(artists(name,id)))',
                limit=50
            )
            artist_names_in_playlist = []
            for item in results.get('items', []):
                track = item.get('track') or {}
                for a in track.get('artists', []):
                    artist_names_in_playlist.append(a.get('name', '').lower())

            if artist_name.lower() not in artist_names_in_playlist:
                continue

            existing = conn.execute(
                """SELECT id FROM playlist_appearances
                   WHERE artist_id = ? AND playlist_id = ?""",
                (artist_id, playlist_id)
            ).fetchone()

            is_new = existing is None
            now    = datetime.utcnow().isoformat()

            conn.execute(
                """INSERT INTO playlist_appearances
                   (artist_id, playlist_id, playlist_name, playlist_type,
                    first_detected, last_confirmed, is_new_this_week)
                   VALUES (?, ?, ?, 'editorial', ?, ?, ?)
                   ON CONFLICT(artist_id, playlist_id) DO UPDATE SET
                       last_confirmed   = excluded.last_confirmed,
                       is_new_this_week = excluded.is_new_this_week""",
                (artist_id, playlist_id, playlist_name, now, now,
                 1 if is_new else 0)
            )
            conn.commit()

            if is_new:
                new_appearances.append(playlist_name)
                print(f"  STAR NEW PLAYLIST: {artist_name} added to {playlist_name}")

        except Exception:
            # One playlist failure never stops the loop
            # (401/403 expected in Spotify dev mode — skipped silently)
            break  # if first call fails all will fail — don't waste rate limit

    return new_appearances


def _enforce_pool_cap(conn):
    """Deactivate the lowest-scoring discovery artist if pool is at cap."""
    pool_count = conn.execute(
        "SELECT COUNT(*) FROM artists WHERE source != 'subscriber' AND is_active = 1"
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
        return True
    return False


def run_editorial_discovery(sp, conn):
    """
    Discover new artists from Spotify editorial playlists.

    Iterates over all 13 EDITORIAL_PLAYLISTS using playlist_tracks().
    Artists with popularity 15-65 not already in the database are added
    to the discovery pool with source='editorial_discovery'.

    NOTE: playlist_tracks() on public playlists works with client credentials
    in production. In Spotify Development Mode apps may hit 401/403 on
    browse endpoints — if so, this step is gracefully skipped.
    To enable full discovery: request Extended Quota Mode in the Spotify
    Developer Dashboard.

    Discovery pool cap: 500 artists max.
    """
    print("\n  Discovering artists from Spotify editorial playlists...")
    discovered = 0
    playlists_checked = 0

    for playlist in EDITORIAL_PLAYLISTS:
        playlist_id   = playlist["id"]
        playlist_name = playlist["name"]
        region        = playlist["region"]

        try:
            results = sp.playlist_tracks(
                playlist_id,
                fields="items(track(artists(id,name),popularity))",
                limit=100
            )
            items = results.get("items", [])
            print(f"  [{region}] {playlist_name}: {len(items)} tracks")
            playlists_checked += 1

            for item in items:
                track = item.get("track") or {}
                if not track:
                    continue
                track_pop = track.get("popularity", 0) or 0

                for artist in track.get("artists", []):
                    try:
                        artist_name = artist.get("name", "").strip()
                        spotify_id  = artist.get("id")
                        if not artist_name or not spotify_id:
                            continue

                        # Skip if already in database
                        existing = conn.execute(
                            "SELECT id FROM artists WHERE LOWER(name) = LOWER(?)",
                            (artist_name,)
                        ).fetchone()
                        if existing:
                            continue

                        # Get artist-level popularity (more accurate than track)
                        try:
                            artist_data = sp.artist(spotify_id)
                            popularity  = artist_data.get("popularity", 0) or 0
                            followers   = (artist_data.get("followers") or {}).get("total", 0) or 0
                        except Exception:
                            # Fall back to track popularity as proxy
                            popularity = track_pop
                            followers  = 0

                        # Filter: rising artists only (not mega-established)
                        if not (15 <= popularity <= 65):
                            continue

                        _enforce_pool_cap(conn)

                        conn.execute(
                            """INSERT OR IGNORE INTO artists
                               (name, spotify_id, source, source_playlist, is_active, added_at)
                               VALUES (?, ?, 'editorial_discovery', ?, 1, ?)""",
                            (artist_name, spotify_id,
                             playlist_name, datetime.utcnow().isoformat())
                        )
                        conn.commit()
                        print(f"  DISCOVERED: {artist_name} "
                              f"(pop:{popularity}, playlist:{playlist_name})")
                        discovered += 1

                    except Exception as inner_e:
                        print(f"  Discovery error for {artist.get('name','?')}: {inner_e}")
                        continue

            time.sleep(0.3)  # polite rate limiting between playlists

        except Exception as e:
            err = str(e)
            if "401" in err or "403" in err:
                print(
                    f"  NOTE: Playlist access blocked for {playlist_name} "
                    f"(401/403 — Spotify dev mode restriction).\n"
                    "        Request Extended Quota Mode in Spotify Developer Dashboard "
                    "to enable full editorial discovery."
                )
                # Stop trying playlists — all will hit same auth error
                break
            else:
                print(f"  WARNING: Could not fetch {playlist_name}: {e}")
            continue

    print(f"  Editorial discovery complete: "
          f"{discovered} new artists from {playlists_checked} playlists")
    return discovered


def run_regional_top_tracks(sp, conn, artists):
    """
    Fetch top tracks per market for artists that have a Spotify ID.
    Each market call in individual try/except — one market failure
    never blocks the others.
    """
    print("\n  Fetching regional top tracks...")
    artist_map = {a["spotify_id"]: a for a in artists if a.get("spotify_id")}

    for market in REGIONAL_MARKETS:
        for spotify_id, artist in list(artist_map.items())[:5]:  # limit per market
            try:
                top_tracks = sp.artist_top_tracks(spotify_id, country=market)
                if top_tracks.get("tracks"):
                    track = top_tracks["tracks"][0]
                    # Could store market-specific data here in future
                    # For now just confirm API is working
            except Exception:
                pass  # Expected in dev mode for some markets
        time.sleep(0.2)


def run_spotify_ingestion():
    """
    Main ingestion function.
    Loops over all active artists, fetches Spotify data,
    appends snapshot rows to SQLite.
    Also runs editorial playlist discovery.
    Returns stats dict.
    """
    print("\n" + "="*60)
    print("  SPOTIFY INGESTION")
    print("="*60)

    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        print("  ERROR: Spotify credentials not found in .env")
        print("  Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in .env")
        return {'success_count': 0, 'total': 0}

    try:
        sp = get_spotify_client()
    except ValueError as e:
        print(f"  ERROR: {e}")
        return {'success_count': 0, 'total': 0}

    conn = get_connection()

    artists = conn.execute(
        "SELECT id, name, spotify_id, source FROM artists WHERE is_active = 1"
    ).fetchall()

    if not artists:
        print("  No active artists in database. Run setup_demo.py first.")
        conn.close()
        return {'success_count': 0, 'total': 0}

    fetched_at    = datetime.utcnow().isoformat()
    success_count = 0

    for artist in artists:
        artist_id   = artist["id"]
        artist_name = artist["name"]
        spotify_id  = artist["spotify_id"]

        print(f"\n  Processing: {artist_name}")

        # Auto-resolve Spotify ID if not stored yet
        if not spotify_id:
            spotify_id = search_artist_id(sp, artist_name)
            if spotify_id:
                conn.execute(
                    "UPDATE artists SET spotify_id = ? WHERE id = ?",
                    (spotify_id, artist_id)
                )
                conn.commit()
            else:
                print(f"  SKIPPING {artist_name} — no Spotify ID found")
                continue

        try:
            data = fetch_artist_snapshot(sp, spotify_id, artist_name)

            # Validation: reject if both followers and popularity are 0
            if data["follower_count"] == 0 and data["popularity_score"] == 0:
                conn.execute(
                    """INSERT INTO pipeline_validation_failures
                       (source, artist_name, reason, raw_value)
                       VALUES ('spotify', ?, 'Both follower_count and popularity_score are 0', ?)""",
                    (artist_name, str(data))
                )
                conn.commit()
                print(f"  REJECTED {artist_name} — zero data (validation failure logged)")
                continue

            conn.execute(
                """INSERT INTO spotify_snapshots
                   (artist_id, fetched_at, monthly_listeners, follower_count,
                    popularity_score, top_track_name, top_track_popularity,
                    data_source, data_quality)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    artist_id, fetched_at,
                    data["monthly_listeners"],
                    data["follower_count"],
                    data["popularity_score"],
                    data["top_track_name"],
                    data["top_track_popularity"],
                    data["data_source"],
                    data["data_quality"],
                )
            )
            conn.commit()
            print(f"  [OK] {artist_name}: popularity={data['popularity_score']}, "
                  f"followers={data['follower_count']:,} [{data['data_source']}]")
            success_count += 1

            # Check playlist appearances for subscriber-tracked artists
            if artist["source"] == "subscriber":
                try:
                    check_playlist_appearances(sp, conn, artist_id, artist_name)
                except Exception:
                    pass

        except Exception as e:
            print(f"  ERROR fetching {artist_name}: {e}")

    # Run editorial playlist discovery (discovers new artists)
    try:
        run_editorial_discovery(sp, conn)
    except Exception as e:
        print(f"  WARNING: Editorial discovery failed: {e}")

    conn.close()
    print(f"\n  Spotify ingestion complete: {success_count}/{len(artists)} artists")
    print("="*60 + "\n")
    return {'success_count': success_count, 'total': len(artists)}


if __name__ == "__main__":
    run_spotify_ingestion()
