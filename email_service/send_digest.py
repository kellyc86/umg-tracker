"""
email_service/send_digest.py

Builds and sends the weekly digest email.
Supports three modes:
  - 'prototype' : send immediately to all active subscribers (layout testing)
  - 'daily'     : same with daily label
  - 'weekly'    : Monday morning send

Returns stats dict so run_pipeline.py can log emails_sent.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dotenv import load_dotenv
load_dotenv(dotenv_path=os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

import sendgrid
from sendgrid.helpers.mail import Mail
from jinja2 import Environment, FileSystemLoader
from datetime import datetime

from pipeline.ingest.press_ingest import PRESS_SOURCES
from database.db import get_connection, get_active_subscribers, get_subscriber_artists

SENDGRID_API_KEY   = os.getenv("SENDGRID_API_KEY", "")
EMAIL_FROM_ADDRESS = os.getenv("EMAIL_FROM", "noreply@umgtracker.com")
EMAIL_FROM_NAME    = os.getenv("EMAIL_FROM_NAME", "UMG Artist Intelligence")

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
jinja_env    = Environment(loader=FileSystemLoader(TEMPLATE_DIR))


def format_number(value):
    """Format large numbers with commas: 1234567 → 1,234,567"""
    try:
        return f"{int(value):,}"
    except (ValueError, TypeError):
        return str(value) if value is not None else "—"


jinja_env.filters["format_number"] = format_number


def get_momentum_band(score):
    """Return band label for a momentum score."""
    if score is None:
        return "Monitoring"
    if score >= 70:
        return "Breakout territory"
    elif score >= 40:
        return "Active momentum"
    else:
        return "Monitoring"


def build_artist_data(artist):
    """
    Pull the latest snapshot data for one artist.
    Returns a dict ready to pass into the Jinja2 template.
    Includes chart positions if the artist is currently charting.
    """
    conn = get_connection()
    aid  = artist["id"]

    # Latest Spotify snapshot
    spotify = conn.execute(
        """SELECT * FROM spotify_snapshots
           WHERE artist_id = ? ORDER BY fetched_at DESC LIMIT 1""",
        (aid,)
    ).fetchone()

    # Previous Spotify snapshot for growth calc
    prev_spotify = conn.execute(
        """SELECT monthly_listeners FROM spotify_snapshots
           WHERE artist_id = ? ORDER BY fetched_at DESC LIMIT 1 OFFSET 1""",
        (aid,)
    ).fetchone()

    # Latest Instagram snapshot
    instagram = conn.execute(
        """SELECT * FROM instagram_snapshots
           WHERE artist_id = ? ORDER BY fetched_at DESC LIMIT 1""",
        (aid,)
    ).fetchone()

    # Press articles mentioning this artist (14-day window, recency weighted)
    press_rows = conn.execute(
        """SELECT source_name, source_tier, article_title, article_url, published_at,
                  recency_weight
           FROM press_articles
           WHERE artists_mentioned LIKE ?
           AND published_at >= datetime('now', '-14 days')
           ORDER BY recency_weight DESC, published_at DESC
           LIMIT 3""",
        (f"%{artist['name']}%",)
    ).fetchall()

    # Chart positions for this artist (this week)
    chart_rows = conn.execute(
        """SELECT chart_name, chart_position, last_week_position,
                  weeks_on_chart, track_title, is_new_entry,
                  CASE
                      WHEN last_week_position IS NULL THEN NULL
                      ELSE last_week_position - chart_position
                  END as movement
           FROM chart_history
           WHERE LOWER(artist_name) = LOWER(?)
           AND chart_date >= date('now', '-7 days')
           ORDER BY chart_position ASC""",
        (artist["name"],)
    ).fetchall()

    # Latest momentum score
    momentum_row = conn.execute(
        """SELECT * FROM weekly_momentum
           WHERE artist_id = ? ORDER BY week_start DESC LIMIT 1""",
        (aid,)
    ).fetchone()

    conn.close()

    # Growth calc
    growth_pct = 0.0
    if spotify and prev_spotify:
        curr = spotify["monthly_listeners"] or 0
        prev = prev_spotify["monthly_listeners"] or 0
        if prev > 0:
            growth_pct = round(((curr - prev) / prev) * 100, 1)

    # Press articles
    press_articles = []
    for p in press_rows:
        press_articles.append({
            "source":    p["source_name"],
            "tier":      p["source_tier"],
            "headline":  p["article_title"],
            "url":       p["article_url"],
            "published": p["published_at"][:10] if p["published_at"] else "",
        })

    # Chart data
    charts = [dict(r) for r in chart_rows] if chart_rows else []

    # Instagram data — null if rate-limited
    ig_rate_limited   = instagram and instagram["rate_limited"] == 1 if instagram else False
    ig_engagement     = None
    ig_followers      = None
    ig_latest_url     = None
    ig_latest_likes   = None
    ig_latest_comments = None

    if instagram and not ig_rate_limited:
        if instagram["engagement_rate"] is not None:
            ig_engagement = round(instagram["engagement_rate"], 2)
        ig_followers      = instagram["follower_count"]
        ig_latest_url     = instagram["latest_post_url"]
        ig_latest_likes   = instagram["latest_post_likes"]
        ig_latest_comments = instagram["latest_post_comments"]

    momentum_score = momentum_row["momentum_score"] if momentum_row else None

    return {
        "name":                 artist["name"],
        "instagram_handle":     artist.get("instagram_handle", ""),
        "tracking_since":       artist.get("added_at", "")[:10] if artist.get("added_at") else "Today",
        "momentum_score":       momentum_score,
        "momentum_band":        get_momentum_band(momentum_score),
        "follower_count":       spotify["follower_count"] if spotify else 0,
        "popularity_score":     spotify["popularity_score"] if spotify else 0,
        "spotify_growth_pct":   growth_pct,
        "top_track":            spotify["top_track_name"] if spotify else None,
        "instagram_engagement": ig_engagement,
        "instagram_followers":  ig_followers,
        "latest_post_likes":    ig_latest_likes,
        "latest_post_comments": ig_latest_comments,
        "latest_post_url":      ig_latest_url,
        "ig_rate_limited":      ig_rate_limited,
        "breakout_flag":        momentum_row["breakout_flag"] if momentum_row else 0,
        "press_articles":       press_articles,
        "charts":               charts,
    }


def build_global_top_10():
    """Return the top 10 artists by momentum score this week."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT a.name as artist_name,
                  wm.momentum_score,
                  wm.spotify_growth_pct,
                  wm.news_article_count,
                  wm.breakout_flag,
                  COALESCE(pws.total_mentions, 0) as press_mentions,
                  COALESCE(pws.press_score, 0.0) as press_score
           FROM weekly_momentum wm
           JOIN artists a ON a.id = wm.artist_id
           LEFT JOIN press_weekly_summary pws
               ON pws.artist_id = a.id AND pws.week_start = wm.week_start
           WHERE wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
           ORDER BY wm.momentum_score DESC
           LIMIT 10"""
    ).fetchall()

    results = []
    for r in rows:
        d = dict(r)
        # Band label
        score = d.get("momentum_score") or 0
        d["band"] = "Breakout territory" if score >= 70 else (
            "Active momentum" if score >= 40 else "Monitoring"
        )
        # Chart entry this week
        chart = conn.execute(
            """SELECT chart_name, chart_position, is_new_entry
               FROM chart_history
               WHERE LOWER(artist_name) = LOWER(?)
               AND chart_date >= date('now', '-7 days')
               ORDER BY is_new_entry DESC, chart_position ASC
               LIMIT 1""",
            (r["artist_name"],)
        ).fetchone()
        d["chart_entry"] = dict(chart) if chart else None
        results.append(d)

    conn.close()
    return results


def build_chart_new_entrants():
    """Return artists that entered a chart for the first time this week."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT artist_name, chart_name, chart_position,
                  market, track_title, chart_date
           FROM chart_history
           WHERE is_new_entry = 1
           AND chart_date >= date('now', '-7 days')
           ORDER BY chart_name, chart_position ASC"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def build_regional_trends():
    """
    Build regional top-5 per market.
    v1: uses global momentum as proxy.
    v2: will use Spotify market-specific top_tracks data.
    """
    conn = get_connection()
    rows = conn.execute(
        """SELECT a.name as artist_name, wm.momentum_score, wm.spotify_growth_pct
           FROM weekly_momentum wm
           JOIN artists a ON a.id = wm.artist_id
           WHERE wm.week_start = (SELECT MAX(week_start) FROM weekly_momentum)
           ORDER BY wm.momentum_score DESC
           LIMIT 20"""
    ).fetchall()
    conn.close()
    all_artists = [dict(r) for r in rows]
    return {
        "UK & Ireland": all_artists[:5],
        "USA":          all_artists[:5],
        "Europe":       all_artists[:5],
        "Asia":         all_artists[:5],
    }


def build_top_press_stories():
    """Return top 5 press stories by recency_weight from past 14 days."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT source_name, source_tier, article_title, article_url,
                  published_at, recency_weight, artists_mentioned
           FROM press_articles
           WHERE published_at >= datetime('now', '-14 days')
           ORDER BY recency_weight DESC, published_at DESC
           LIMIT 5"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def render_email(subscriber_id):
    """Render the HTML email for one subscriber."""
    subscriber_artists_raw = get_subscriber_artists(subscriber_id)
    your_artists    = [build_artist_data(a) for a in subscriber_artists_raw]
    global_top_10   = build_global_top_10()
    regional_trends = build_regional_trends()
    chart_entrants  = build_chart_new_entrants()
    top_stories     = build_top_press_stories()

    conn_tmp   = get_connection()
    # Get artists_to_watch from database (pre-computed by press_ingest)
    atw_rows = conn_tmp.execute(
        """SELECT atw.*, a.name as artist_name
           FROM artists_to_watch atw
           JOIN artists a ON a.id = atw.artist_id
           WHERE atw.week_start = (SELECT MAX(week_start) FROM artists_to_watch)
           ORDER BY atw.compound_score DESC
           LIMIT 5"""
    ).fetchall()
    artists_to_watch = [dict(r) for r in atw_rows]
    conn_tmp.close()

    template = jinja_env.get_template("digest.html")
    html = template.render(
        report_date        = datetime.utcnow().strftime("%B %d, %Y"),
        artist_count       = len(your_artists),
        your_artists       = your_artists,
        global_top_10      = global_top_10,
        regional_trends    = regional_trends,
        artists_to_watch   = artists_to_watch,
        chart_entrants     = chart_entrants,
        top_stories        = top_stories,
        press_sources_count = len(PRESS_SOURCES),
        unsubscribe_url    = "https://umgtracker.github.io/#manage",
        manage_url         = "https://umgtracker.github.io/#manage",
        website_url        = "https://umgtracker.github.io",
    )
    return html


def send_email(to_address, html_content, mode="prototype"):
    """
    Send one email via SendGrid.
    Status 202 = accepted for delivery.
    """
    if not SENDGRID_API_KEY:
        print(f"  NOTE: SENDGRID_API_KEY not set — saving email preview locally")
        preview_path = os.path.join(os.path.dirname(__file__), f"email_preview_{mode}.html")
        with open(preview_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"  Preview saved: {preview_path}")
        return True

    subject_map = {
        "prototype": f"UMG Artist Intelligence — Test {datetime.utcnow().strftime('%b %d')}",
        "daily":     f"Artist Intelligence — {datetime.utcnow().strftime('%A %b %d')}",
        "weekly":    f"Artist Intelligence — Week of {datetime.utcnow().strftime('%B %d, %Y')} | Weekly Digest",
    }

    print(f"  SendGrid: {EMAIL_FROM_ADDRESS} → {to_address}")

    sg = sendgrid.SendGridAPIClient(api_key=SENDGRID_API_KEY)
    message = Mail(
        from_email   = (EMAIL_FROM_ADDRESS, EMAIL_FROM_NAME),
        to_emails    = to_address,
        subject      = subject_map.get(mode, "UMG Artist Intelligence"),
        html_content = html_content,
    )

    try:
        response = sg.send(message)
        print(f"  [OK] Status {response.status_code} — accepted by SendGrid")
        if response.status_code == 202:
            print(f"    Check spam if email doesn't arrive within 5 minutes")
            print(f"    Verify sender: https://app.sendgrid.com/settings/sender_auth")

        # Save local copy
        preview_path = os.path.join(os.path.dirname(__file__), f"last_sent_{mode}.html")
        with open(preview_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"    Local copy: {preview_path}")
        return True

    except Exception as e:
        print(f"  ERROR sending to {to_address}: {e}")
        error_path = os.path.join(os.path.dirname(__file__), f"failed_email_{mode}.html")
        with open(error_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"  Failed email saved: {error_path}")
        return False


def run_email_send(mode="prototype"):
    """
    Main email send function.
    Returns stats dict with sent_count.
    """
    print("\n" + "="*60)
    print(f"  EMAIL SEND ({mode.upper()})")
    print("="*60)

    subscribers = get_active_subscribers()

    if not subscribers:
        print("  No active subscribers. Add one via the website or API.")
        return {'sent_count': 0}

    conn       = get_connection()
    sent_count = 0

    for sub in subscribers:
        sub_id = sub["id"]
        email  = sub["email"]

        # Skip example/test emails
        if "example.com" in email or "example" in email.split("@")[0]:
            print(f"  SKIPPING test email: {email}")
            continue

        print(f"\n  Building email for: {email}")

        try:
            html    = render_email(sub_id)
            success = send_email(email, html, mode)

            if success:
                conn.execute(
                    """INSERT INTO email_log (subscriber_id, email_type, status)
                       VALUES (?, ?, 'sent')""",
                    (sub_id, mode)
                )
                sent_count += 1

        except Exception as e:
            print(f"  ERROR building/sending email for {email}: {e}")
            conn.execute(
                """INSERT INTO email_log (subscriber_id, email_type, status)
                   VALUES (?, ?, 'failed')""",
                (sub_id, mode)
            )

    conn.commit()
    conn.close()
    print(f"\n  Email send complete: {sent_count}/{len(subscribers)} sent")
    print("="*60 + "\n")
    return {'sent_count': sent_count}


if __name__ == "__main__":
    run_email_send(mode="prototype")
