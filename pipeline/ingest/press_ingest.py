"""
pipeline/ingest/press_ingest.py

Fetches from 16 curated music publications via RSS.
No API key needed. Free, reliable, music-specific.

KEY PRINCIPLES (Kleppmann Chapter 11):
  - Event time not processing time: filter by published_at, not fetched_at
  - 14-day sliding window with recency weighting
  - Deduplication: UNIQUE on article_url + Jaccard > 0.8 within 48h

Each source weighted by editorial credibility (tier 1-3).
recency_weight = source_weight × recency_multiplier
  days 1-7:  multiplier = 1.0
  days 8-14: multiplier = 0.5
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

import feedparser
import time
import re
import html as html_module
from datetime import datetime, timedelta
from database.db import get_connection

try:
    import requests
    from bs4 import BeautifulSoup
    BS4_AVAILABLE = True
except ImportError:
    BS4_AVAILABLE = False


# ── Publication registry ──────────────────────────────────────────────────────

PRESS_SOURCES = [

    # Tier 1: A-list tastemakers
    {
        "name":               "Pitchfork",
        "rss_url":            "https://pitchfork.com/feed/feed-news/rss",
        "credibility_weight": 1.0,
        "tier":               1,
        "region":             "Global",
    },
    {
        "name":               "Pitchfork Reviews",
        "rss_url":            "https://pitchfork.com/feed/feed-album-reviews/rss",
        "credibility_weight": 1.0,
        "tier":               1,
        "region":             "Global",
    },
    {
        "name":               "Rolling Stone",
        "rss_url":            "https://www.rollingstone.com/music/feed/",
        "credibility_weight": 0.95,
        "tier":               1,
        "region":             "USA",
    },
    {
        "name":               "NME",
        "rss_url":            "https://www.nme.com/news/music/feed",
        "credibility_weight": 0.90,
        "tier":               1,
        "region":             "UK",
    },
    {
        "name":               "Pigeons & Planes",
        "rss_url":            "https://www.pigeonsandplanes.com/feed",
        "rss_fallback":       "https://www.pigeonsandplanes.com/feed/",
        "bs4_fallback":       "https://www.pigeonsandplanes.com/read",
        "credibility_weight": 0.85,
        "tier":               1,
        "region":             "Global",
    },
    {
        "name":               "Dazed",
        "rss_url":            "https://www.dazeddigital.com/rss",
        "rss_fallback":       "https://www.dazeddigital.com/feed",
        "bs4_fallback":       "https://www.dazeddigital.com/music",
        "credibility_weight": 0.85,
        "tier":               1,
        "region":             "UK",
    },
    {
        "name":               "The FADER",
        "rss_url":            "https://www.thefader.com/rss",
        "rss_fallback":       "https://www.thefader.com/feed",
        "bs4_fallback":       "https://www.thefader.com/music",
        "credibility_weight": 0.90,
        "tier":               1,
        "region":             "USA",
    },

    # Tier 2: Strong trade and cultural press
    {
        "name":               "Stereogum",
        "rss_url":            "https://www.stereogum.com/feed/",
        "credibility_weight": 0.75,
        "tier":               2,
        "region":             "Global",
    },
    {
        "name":               "Music Business Worldwide",
        "rss_url":            "https://www.musicbusinessworldwide.com/feed/",
        "credibility_weight": 0.80,
        "tier":               2,
        "region":             "Global",
    },
    {
        "name":               "Billboard",
        "rss_url":            "https://www.billboard.com/feed/",
        "credibility_weight": 0.85,
        "tier":               2,
        "region":             "USA",
    },
    {
        "name":               "The Guardian Music",
        "rss_url":            "https://www.theguardian.com/music/rss",
        "credibility_weight": 0.80,
        "tier":               2,
        "region":             "UK/Global",
    },
    {
        "name":               "Consequence",
        "rss_url":            "https://consequence.net/feed/",
        "credibility_weight": 0.70,
        "tier":               2,
        "region":             "USA",
    },
    {
        "name":               "The Line of Best Fit",
        "rss_url":            "https://www.thelineofbestfit.com/feed",
        "rss_fallback":       "https://www.thelineofbestfit.com/rss",
        "bs4_fallback":       "https://www.thelineofbestfit.com/features",
        "credibility_weight": 0.80,
        "tier":               2,
        "region":             "UK",
    },

    # Tier 3: Supplementary regional and genre sources
    {
        "name":               "DIY Magazine",
        "rss_url":            "https://diymag.com/feed",
        "credibility_weight": 0.70,
        "tier":               3,
        "region":             "UK",
    },
    {
        "name":               "Clash Music",
        "rss_url":            "https://www.clashmusic.com/feed/",
        "credibility_weight": 0.65,
        "tier":               3,
        "region":             "UK",
    },
    {
        "name":               "Bandcamp Daily",
        "rss_url":            "https://daily.bandcamp.com/feed",
        "credibility_weight": 0.65,
        "tier":               3,
        "region":             "Global",
    },
]


# ── Utility functions ─────────────────────────────────────────────────────────

def fetch_article_text(url, timeout=8):
    """
    Attempt to fetch full article text using newspaper3k.
    Returns clean text string, max 2000 chars, or None.
    """
    try:
        from newspaper import Article
        art = Article(url, request_timeout=timeout)
        art.download()
        art.parse()
        text = art.text.strip()
        if len(text) > 150:
            text = re.sub(r'\s+', ' ', text)
            return text[:2000]
    except Exception:
        pass
    return None


def extract_clean_summary(entry):
    """
    Extract a clean summary from an RSS entry.
    Tries multiple RSS fields. Strips HTML, decodes entities.
    Returns None if nothing useful found.
    """
    candidates = []

    for field in ['summary', 'description', 'subtitle']:
        val = (entry.get(field, '') if isinstance(entry, dict)
               else getattr(entry, field, ''))
        if val:
            candidates.append(val)

    content = (entry.get('content', []) if isinstance(entry, dict)
               else getattr(entry, 'content', []))
    for c in (content if isinstance(content, list) else [content]):
        if isinstance(c, dict):
            candidates.append(c.get('value', ''))
        elif isinstance(c, str):
            candidates.append(c)

    for raw in candidates:
        if not raw or len(raw) < 30:
            continue
        # Strip HTML tags
        clean = re.sub(r'<[^>]+>', ' ', str(raw))
        # Decode HTML entities (&#8216; → ', &amp; → &, etc.)
        clean = html_module.unescape(clean)
        # Collapse whitespace
        clean = re.sub(r'\s+', ' ', clean).strip()
        # Remove RSS boilerplate
        clean = re.sub(
            r'(The post .{0,100} appeared first on .*|'
            r'Continue reading\.{0,3}|'
            r'Read (?:more|the full|on)\.{0,3}|'
            r'\[.*?\]|'
            r'Click here.*)',
            '', clean, flags=re.IGNORECASE
        ).strip()
        if len(clean) > 60:
            return clean[:400] if len(clean) > 400 else clean

    return None


def find_mentioned_artists(title, summary, full_text, all_artist_names):
    """
    Search the full article text for artist name mentions.
    Uses the richest available text: full_text > summary > title.
    Word boundary matching for precision.
    Returns comma-separated string of matched names, or None.
    """
    # Use the richest available text
    search_text = ' '.join(filter(None, [
        title,
        summary or '',
        (full_text or '')[:1000]
    ])).lower()

    mentioned = []
    for name in all_artist_names:
        if len(name) < 3:
            continue
        pattern = r'\b' + re.escape(name.lower()) + r'\b'
        if re.search(pattern, search_text):
            mentioned.append(name)
    return ', '.join(mentioned) if mentioned else None


def compute_recency_weight(source_weight, published_at):
    """
    Event-time recency weighting.
    days 1-7: multiplier = 1.0 (full weight)
    days 8-14: multiplier = 0.5 (half weight)
    """
    try:
        if isinstance(published_at, str):
            pub = datetime.fromisoformat(published_at.replace('Z', '+00:00'))
            pub = pub.replace(tzinfo=None)
        else:
            pub = published_at

        days_old = (datetime.utcnow() - pub).days
        multiplier = 1.0 if days_old <= 7 else 0.5
        return round(source_weight * multiplier, 4)
    except Exception:
        return source_weight * 0.5


def jaccard_similarity(title_a, title_b):
    """Token-level Jaccard similarity between two article titles."""
    set_a = set(title_a.lower().split())
    set_b = set(title_b.lower().split())
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def is_duplicate(conn, article_title, source_name, published_at):
    """
    True if a similar article exists (Jaccard > 0.8) from the same source
    within 48 hours. Prevents near-duplicate articles from multiple runs.
    """
    try:
        cutoff_48h = (datetime.utcnow() - timedelta(hours=48)).isoformat()
        existing = conn.execute(
            """SELECT article_title FROM press_articles
               WHERE source_name = ?
               AND fetched_at >= ?""",
            (source_name, cutoff_48h)
        ).fetchall()
        for row in existing:
            if jaccard_similarity(article_title, row["article_title"]) > 0.8:
                return True
    except Exception:
        pass
    return False


def fetch_feed_rss(source):
    """
    Parse one RSS feed. Returns articles from the past 14 days.
    Event time: uses published_parsed (when article was published).
    """
    cutoff = datetime.utcnow() - timedelta(days=14)
    urls   = [source["rss_url"]]
    if "rss_fallback" in source:
        urls.append(source["rss_fallback"])

    for url in urls:
        try:
            d = feedparser.parse(url)
            if not d.entries:
                continue

            articles = []
            for entry in d.entries:
                if not hasattr(entry, "published_parsed") or not entry.published_parsed:
                    continue

                try:
                    published = datetime(*entry.published_parsed[:6])
                except Exception:
                    continue

                if published < cutoff:
                    continue

                title   = getattr(entry, "title", "").strip()
                url_art = getattr(entry, "link",  "")
                summary = extract_clean_summary(entry)

                if not title or not url_art:
                    continue

                recency_weight = compute_recency_weight(
                    source["credibility_weight"], published
                )

                articles.append({
                    "title":          title,
                    "url":            url_art,
                    "summary":        summary,
                    "published":      published.isoformat(),
                    "source":         source["name"],
                    "weight":         source["credibility_weight"],
                    "recency_weight": recency_weight,
                    "region":         source.get("region", "Global"),
                    "tier":           source["tier"],
                })

            return articles

        except Exception:
            continue

    return []


def fetch_feed_bs4(source):
    """
    BeautifulSoup fallback scraper for publications whose RSS is unreliable.
    """
    if not BS4_AVAILABLE or "bs4_fallback" not in source:
        return []

    url = source["bs4_fallback"]
    articles = []

    JUNK_TITLES = {
        "read", "privacy policy", "terms", "about", "contact",
        "newsletter", "advertise", "subscribe", "cookies", "home",
        "music", "news", "features", "reviews", "shop", "archive",
    }

    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        }
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        from urllib.parse import urljoin
        seen_urls = set()

        candidates = soup.find_all("article")
        if not candidates:
            candidates = soup.find_all(class_=re.compile(r"post|article|story|entry"))
        if not candidates:
            candidates = soup.find_all(["h2", "h3"])

        for el in candidates[:30]:
            try:
                link_el = el.find("a", href=True)
                if not link_el:
                    continue
                title = link_el.get_text(strip=True)
                if not title or len(title) < 15:
                    continue
                if title.lower().strip() in JUNK_TITLES:
                    continue
                if len(title.split()) < 3:
                    continue

                art_url = link_el["href"]
                if not art_url.startswith("http"):
                    art_url = urljoin(url, art_url)

                url_lower = art_url.lower()
                if any(x in url_lower for x in [
                    "privacy", "terms", "about", "contact", "newsletter",
                    "advertise", "subscribe", "cookie", "#"
                ]):
                    continue

                if art_url in seen_urls:
                    continue
                seen_urls.add(art_url)

                summary = None
                p = el.find("p")
                if p:
                    raw = p.get_text(strip=True)
                    if len(raw) > 20:
                        summary = raw[:250]

                published = datetime.utcnow()
                recency_weight = compute_recency_weight(
                    source["credibility_weight"], published
                )

                articles.append({
                    "title":          title,
                    "url":            art_url,
                    "summary":        summary,
                    "published":      published.isoformat(),
                    "source":         source["name"],
                    "weight":         source["credibility_weight"],
                    "recency_weight": recency_weight,
                    "region":         source.get("region", "Global"),
                    "tier":           source["tier"],
                })

            except Exception:
                continue

    except Exception as e:
        print(f"  BS4 fallback error for {source['name']}: {e}")

    return articles


def artist_mentioned_in(artist_name, article):
    """
    Case-insensitive whole-word match for artist name in title + summary.
    """
    text    = f"{article['title']} {article.get('summary', '')}".lower()
    name    = artist_name.lower()
    pattern = re.compile(r'\b' + re.escape(name) + r'\b')
    return bool(pattern.search(text))


def compute_press_score(mentions):
    """
    Weighted press credibility score, normalised to 0-100.
    5 Tier 1 mentions = 100. Capped at 100.
    """
    if not mentions:
        return 0.0
    raw = sum(m["weight"] for m in mentions)
    return round(min(100.0, (raw / 5.0) * 100), 1)


# ── Main ingestion ────────────────────────────────────────────────────────────

def run_press_ingestion():
    """
    Main ingestion loop.
    Fetches all 16 feeds, stores all articles in press_articles,
    matches against tracked artists, stores press_snapshots and
    press_weekly_summary.

    For Tier 1 articles: fetches full article text using newspaper3k
    to improve artist name matching and NER quality.
    """
    print("\n" + "="*60)
    print(f"  PRESS INGESTION ({len(PRESS_SOURCES)} publications, 14-day window)")
    print("="*60)

    conn = get_connection()

    # Fetch all feeds
    print(f"  Fetching feeds...\n")
    all_articles = []
    live_count   = 0

    for source in PRESS_SOURCES:
        articles = fetch_feed_rss(source)

        if not articles and "bs4_fallback" in source:
            print(f"  [??] {source['name']:<30} RSS empty — trying BS4 fallback")
            articles = fetch_feed_bs4(source)

        all_articles.extend(articles)
        if articles:
            live_count += 1
            print(f"  [OK] {source['name']:<30} {len(articles)} articles")
        else:
            print(f"  [--] {source['name']:<30} unavailable")
        time.sleep(0.4)

    print(f"\n  {live_count}/{len(PRESS_SOURCES)} feeds live | {len(all_articles)} total articles\n")

    # Store all articles in press_articles table (UNIQUE on article_url)
    fetched_at      = datetime.utcnow().isoformat()
    articles_stored = 0

    # Build artist name list for mention detection
    tracked_artists = conn.execute(
        "SELECT id, name FROM artists WHERE is_active = 1"
    ).fetchall()
    all_names = [r["name"] for r in tracked_artists]

    for article in all_articles:
        # Jaccard deduplication
        if is_duplicate(conn, article["title"], article["source"], article["published"]):
            continue

        # Check if this URL already has full_text in the DB (don't re-fetch)
        existing_row = conn.execute(
            "SELECT id, full_text FROM press_articles WHERE article_url = ?",
            (article["url"],)
        ).fetchone()

        full_text = None

        # Fetch full text for Tier 1 articles not already fetched
        if article["tier"] == 1 and article.get("url"):
            if existing_row and existing_row["full_text"]:
                full_text = existing_row["full_text"]
            else:
                full_text = fetch_article_text(article["url"])
                if full_text:
                    print(f"    Full text: {len(full_text)} chars — {article['title'][:50]}")
                time.sleep(1)  # polite between full-text fetches

        # Detect which tracked artists are mentioned
        artists_mentioned = find_mentioned_artists(
            article["title"],
            article.get("summary"),
            full_text,
            all_names,
        )

        # Ensure summary is clean — None if empty
        summary = article.get("summary") or None
        if summary and len(summary.strip()) < 10:
            summary = None

        if existing_row:
            # Update full_text and artists_mentioned if we have new data
            if full_text or artists_mentioned:
                conn.execute(
                    """UPDATE press_articles
                       SET full_text = COALESCE(?, full_text),
                           artists_mentioned = COALESCE(?, artists_mentioned)
                       WHERE id = ?""",
                    (full_text, artists_mentioned, existing_row["id"])
                )
        else:
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO press_articles
                       (fetched_at, source_name, source_tier, source_weight,
                        region, article_title, article_url, article_summary,
                        published_at, recency_weight, artists_mentioned, full_text)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        fetched_at,
                        article["source"],
                        article["tier"],
                        article["weight"],
                        article["region"],
                        article["title"],
                        article["url"],
                        summary,
                        article["published"],
                        article["recency_weight"],
                        artists_mentioned,
                        full_text,
                    )
                )
                articles_stored += 1
            except Exception:
                pass

    conn.commit()
    print(f"  {articles_stored} new articles stored in press_articles")

    # Match articles to tracked artists and store press_snapshots
    week_start = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
    matched    = 0

    for artist in tracked_artists:
        aid      = artist["id"]
        name     = artist["name"]
        mentions = [a for a in all_articles if artist_mentioned_in(name, a)]

        if not mentions:
            continue

        matched += 1
        print(f"  {name}: {len(mentions)} mention(s)")

        for article in sorted(mentions, key=lambda x: x["weight"], reverse=True):
            try:
                conn.execute(
                    """INSERT INTO press_snapshots
                       (artist_id, fetched_at, source_name, source_tier,
                        source_weight, region, article_title, article_url,
                        article_summary, published_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        aid, fetched_at, article["source"], article["tier"],
                        article["weight"], article["region"], article["title"],
                        article["url"], article.get("summary", ""),
                        article["published"]
                    )
                )
            except Exception:
                pass

            tier_star = "*" if article["tier"] == 1 else " "
            print(f"    {tier_star} [{article['source']:<28}] {article['title'][:50]}")

        press_score    = compute_press_score(mentions)
        tier1_mentions = sum(1 for m in mentions if m["tier"] == 1)
        top            = sorted(mentions, key=lambda x: x["weight"], reverse=True)[0]

        conn.execute(
            """INSERT OR REPLACE INTO press_weekly_summary
               (artist_id, week_start, total_mentions, press_score,
                tier1_mentions, top_source, top_headline, top_url)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                aid, week_start, len(mentions), press_score,
                tier1_mentions, top["source"], top["title"], top["url"]
            )
        )

    conn.commit()

    # Build artists_to_watch list
    try:
        watch_list = build_artists_to_watch(conn)
        for entry in watch_list:
            conn.execute(
                """INSERT OR REPLACE INTO artists_to_watch
                   (week_start, artist_id, compound_score, spotify_growth,
                    press_score, instagram_eng, reason, top_source,
                    top_headline, top_url)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    week_start,
                    entry["artist_id"],
                    entry["compound_score"],
                    entry["spotify_growth"],
                    entry["press_score"],
                    entry["instagram_eng"],
                    entry["reason"],
                    entry.get("top_source", ""),
                    entry.get("top_headline", ""),
                    entry.get("top_url", ""),
                )
            )
        conn.commit()
        print(f"\n  {len(watch_list)} artist(s) in Artists to Watch list")
    except Exception as e:
        print(f"  WARNING: Could not build Artists to Watch: {e}")

    conn.close()
    print(f"\n  {matched} artist(s) found in press this week")
    print("="*60 + "\n")

    return {
        'articles_stored': articles_stored,
        'feeds_live':      live_count,
        'artists_matched': matched,
    }


def build_artists_to_watch(conn):
    """
    Cross-reference press score with Spotify and Instagram data
    to produce the Artists to Watch list.
    """
    week_start = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")

    rows = conn.execute("""
        SELECT
            a.name                  as artist_name,
            a.id                    as artist_id,
            wm.spotify_growth_pct   as spotify_growth,
            wm.instagram_engagement as instagram_eng,
            pws.press_score         as press_score,
            pws.tier1_mentions      as tier1_mentions,
            pws.top_source          as top_source,
            pws.top_headline        as top_headline,
            pws.top_url             as top_url
        FROM artists a
        LEFT JOIN weekly_momentum wm
            ON wm.artist_id = a.id
            AND wm.week_start = (
                SELECT MAX(week_start) FROM weekly_momentum
                WHERE week_start IS NOT NULL
            )
        LEFT JOIN press_weekly_summary pws
            ON pws.artist_id = a.id AND pws.week_start = ?
        WHERE a.is_active = 1
    """, (week_start,)).fetchall()

    watch_list = []

    for row in rows:
        r              = dict(row)
        spotify_growth = r.get("spotify_growth") or 0.0
        press_score    = r.get("press_score")    or 0.0
        tier1          = r.get("tier1_mentions") or 0
        ig_eng         = r.get("instagram_eng")  or 0.0

        reasons = []

        if tier1 >= 1 and spotify_growth >= 10:
            reasons.append(
                f"Featured in {r['top_source']} with +{spotify_growth:.0f}% Spotify growth"
            )
        if press_score >= 40 and spotify_growth >= 5:
            reasons.append(
                f"Covered across {tier1} Tier 1 source(s) — press score {press_score:.0f}"
            )
        if press_score >= 20 and ig_eng >= 5.0 and spotify_growth >= 8:
            reasons.append(
                f"{ig_eng:.1f}% Instagram engagement + press coverage converging"
            )

        if not reasons:
            continue

        compound = round(
            (min(spotify_growth, 100) * 0.40) +
            (press_score              * 0.40) +
            (min(ig_eng, 20) * 5      * 0.20),
            1
        )

        watch_list.append({
            "artist_name":    r["artist_name"],
            "artist_id":      r["artist_id"],
            "compound_score": compound,
            "spotify_growth": round(spotify_growth, 1),
            "press_score":    press_score,
            "instagram_eng":  round(ig_eng, 2),
            "top_source":     r.get("top_source", ""),
            "top_headline":   r.get("top_headline", ""),
            "top_url":        r.get("top_url", ""),
            "reason":         " | ".join(reasons),
        })

    watch_list.sort(key=lambda x: x["compound_score"], reverse=True)
    return watch_list[:10]


if __name__ == "__main__":
    run_press_ingestion()
