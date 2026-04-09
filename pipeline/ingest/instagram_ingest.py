"""
pipeline/ingest/instagram_ingest.py
Fetches public Instagram profile data using instaloader.
Works on any public artist/band profile without OAuth.

Limitation (stated clearly): public data only.
Reach, impressions, and story views require Graph API OAuth.
This is documented in the email footer.

Rate limiting: random.uniform(20, 35) seconds between requests.
On 403: wait 60s, retry once, then store all null + rate_limited=1.
engagement_rate = null if ANY of (likes, comments, followers) is null.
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

import instaloader
from datetime import datetime
import time
import random

from database.db import get_connection


def get_loader():
    """
    Return a configured Instaloader instance.
    Anonymous — public profiles only, no credentials needed.
    """
    L = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        compress_json=False,
        quiet=True,
        max_connection_attempts=1,
    )
    return L


def fetch_profile(loader, handle, retry=True):
    """
    Fetch public profile data for one Instagram handle.
    Returns a dict of metrics, or None if unavailable.

    On 403/QueryReturnedBadRequestException:
      - Wait 60 seconds
      - Retry once
      - If still blocked, return {'rate_limited': True}
    """
    handle = handle.lstrip("@").strip()
    try:
        profile = instaloader.Profile.from_username(loader.context, handle)

        latest_likes    = None
        latest_comments = None
        latest_url      = None
        latest_caption  = None

        # Fetch the most recent post only — fast and polite
        try:
            for post in profile.get_posts():
                latest_likes    = post.likes
                latest_comments = post.comments
                latest_url      = f"https://www.instagram.com/p/{post.shortcode}/"
                caption         = post.caption or ""
                latest_caption  = caption[:200]
                break
        except Exception:
            # Can't get post data — null is correct (not zero)
            pass

        followers = profile.followers

        # Null is not zero: only compute engagement_rate if ALL values present
        engagement_rate = None
        if (
            followers is not None and followers > 0 and
            latest_likes is not None and
            latest_comments is not None
        ):
            engagement_rate = round(
                ((latest_likes + latest_comments) / followers) * 100, 4
            )

        return {
            "follower_count":        followers,
            "following_count":       profile.followees,
            "post_count":            profile.mediacount,
            "latest_post_likes":     latest_likes,
            "latest_post_comments":  latest_comments,
            "engagement_rate":       engagement_rate,
            "latest_post_url":       latest_url,
            "latest_post_caption":   latest_caption,
            "rate_limited":          0,
        }

    except instaloader.exceptions.ProfileNotExistsException:
        print(f"  WARNING: Instagram profile @{handle} does not exist")
        return None

    except instaloader.exceptions.PrivateProfileNotFollowedException:
        print(f"  WARNING: @{handle} is private — skipping")
        return None

    except instaloader.exceptions.QueryReturnedBadRequestException:
        # 400 Bad Request — often a rate limit signal
        if retry:
            print(f"  RATE LIMITED @{handle} — waiting 60s, then retrying once")
            time.sleep(60)
            return fetch_profile(loader, handle, retry=False)
        print(f"  RATE LIMITED @{handle} — storing null, rate_limited=1")
        return {"rate_limited": True}

    except Exception as e:
        err_str = str(e).lower()
        # 403 / ConnectionError / Too Many Requests
        if any(x in err_str for x in ["403", "too many", "connection", "rate"]):
            if retry:
                print(f"  BLOCKED @{handle} (403) — waiting 60s, retrying once")
                time.sleep(60)
                return fetch_profile(loader, handle, retry=False)
            print(f"  BLOCKED @{handle} — storing null, rate_limited=1")
            return {"rate_limited": True}

        print(f"  WARNING: Could not fetch @{handle}: {e}")
        return None


def run_instagram_ingestion():
    """
    Main ingestion loop.
    Fetches public Instagram data for all active artists with a handle.
    Inserts append-only snapshot per artist.

    GRACEFUL DEGRADATION:
    If Instagram blocks requests, rate_limited=1 is stored and
    the email will show "Data unavailable this week — will retry
    on next collection cycle."
    """
    print("\n" + "="*60)
    print("  INSTAGRAM INGESTION")
    print("  Rate limit: 20-35s between requests (anonymous scraping)")
    print("="*60)

    loader     = get_loader()
    conn       = get_connection()
    fetched_at = datetime.utcnow().isoformat()

    artists = conn.execute(
        """SELECT id, name, instagram_handle FROM artists
           WHERE is_active = 1 AND instagram_handle IS NOT NULL"""
    ).fetchall()

    if not artists:
        print("  No artists with Instagram handles set.")
        conn.close()
        return {'success_count': 0, 'blocked_count': 0}

    success_count = 0
    blocked_count = 0

    for artist in artists:
        artist_id = artist["id"]
        handle    = artist["instagram_handle"]
        name      = artist["name"]

        print(f"\n  Processing: {name} (@{handle})")

        data = fetch_profile(loader, handle)

        if data is None:
            # Profile not found or private — store null row
            conn.execute(
                """INSERT INTO instagram_snapshots
                   (artist_id, fetched_at, rate_limited)
                   VALUES (?, ?, 0)""",
                (artist_id, fetched_at)
            )
            conn.commit()
            print(f"  [--] Profile unavailable — null row stored")

        elif data.get("rate_limited"):
            # Explicitly rate-limited — store null + rate_limited=1
            conn.execute(
                """INSERT INTO instagram_snapshots
                   (artist_id, fetched_at, follower_count, following_count,
                    post_count, latest_post_likes, latest_post_comments,
                    engagement_rate, latest_post_url, latest_post_caption,
                    rate_limited)
                   VALUES (?, ?, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 1)""",
                (artist_id, fetched_at)
            )
            conn.commit()
            blocked_count += 1
            print(f"  [--] Rate limited — null stored, rate_limited=1")

        else:
            conn.execute(
                """INSERT INTO instagram_snapshots
                   (artist_id, fetched_at, follower_count, following_count,
                    post_count, latest_post_likes, latest_post_comments,
                    engagement_rate, latest_post_url, latest_post_caption,
                    rate_limited)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    artist_id, fetched_at,
                    data["follower_count"],
                    data["following_count"],
                    data["post_count"],
                    data["latest_post_likes"],
                    data["latest_post_comments"],
                    data["engagement_rate"],
                    data["latest_post_url"],
                    data["latest_post_caption"],
                    0,
                )
            )
            conn.commit()
            followers_str = f"{data['follower_count']:,}" if data['follower_count'] else "null"
            eng_str       = f"{data['engagement_rate']}%" if data['engagement_rate'] else "null"
            print(f"  [OK] {followers_str} followers | engagement: {eng_str}")
            success_count += 1

        # Polite delay — random 20-35 seconds to avoid rate limiting
        delay = random.uniform(20, 35)
        print(f"  Waiting {delay:.0f}s before next request...")
        time.sleep(delay)

    conn.close()
    print(f"\n  Instagram ingestion complete: {success_count} ok, {blocked_count} rate-limited")
    if blocked_count > 0:
        print(f"  NOTE: Instagram data will show 'unavailable' in email for blocked artists.")
        print(f"        Full Instagram data requires Meta Business API OAuth.")
    print("="*60 + "\n")

    return {'success_count': success_count, 'blocked_count': blocked_count}


if __name__ == "__main__":
    run_instagram_ingestion()
