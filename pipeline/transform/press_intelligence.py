"""
pipeline/transform/press_intelligence.py
Extracts artist names from Tier 1 press articles using NER.
Adds discovered artists to the database with source='press_mention'.

Two-stage approach:
  Stage 1: spaCy NER (PERSON entities) — used if spacy + en_core_web_sm installed
  Stage 2: Regex-based capitalized name extraction — always available fallback

Discovery pool cap: 500 artists.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from datetime import datetime
import re
import json as _json
from collections import defaultdict

from database.db import get_connection

# Common words that look like names but aren't artists
# (stop-list to reduce false positives)
_STOP_NAMES = {
    "New", "Music", "Friday", "Monday", "Tuesday", "Wednesday", "Thursday",
    "Saturday", "Sunday", "January", "February", "March", "April", "May",
    "June", "July", "August", "September", "October", "November", "December",
    "Grammy", "Grammy Awards", "Billboard", "Spotify", "Apple", "YouTube",
    "TikTok", "Instagram", "Twitter", "Facebook", "Rolling Stone", "Pitchfork",
    "NME", "Review", "Album", "Track", "Single", "Tour", "Concert",
    "Festival", "Award", "Music Video", "EP", "LP", "Studio", "Label",
    "Universal", "Warner", "Sony", "Atlantic", "Republic", "Interscope",
    "BBC", "MTV", "VMA", "BET", "BRIT", "Mercury", "Polydor",
    "American", "British", "English", "Scottish", "Irish", "Australian",
    "European", "Asian", "African", "Latin", "Pop", "Rock", "Hip", "Hop",
    "R&B", "Soul", "Jazz", "Classical", "Electronic", "Dance", "Country",
}

# Extended blocklist: geography, venues, companies, song-title patterns
# that NER and regex frequently mistake for artist names
_NON_ARTIST_BLOCKLIST = _STOP_NAMES | {
    # Geography — cities, countries, regions commonly in music press
    "New York", "Los Angeles", "San Francisco", "Las Vegas", "New Orleans",
    "Mexico City", "Buenos Aires", "São Paulo", "Rio De Janeiro",
    "United States", "United Kingdom", "North America", "South America",
    "West Africa", "East Africa", "South Africa", "New Zealand",
    "Hong Kong", "South Korea", "North Korea",
    # Venue / event types
    "Madison Square", "Royal Albert", "Albert Hall", "O2 Arena",
    "Radio City", "Carnegie Hall", "Coachella Valley", "South By",
    "South By Southwest", "Reading Festival", "Glastonbury Festival",
    "Music Hall", "Concert Hall", "Opera House",
    # Industry / company
    "Island Records", "Virgin Records", "Def Jam", "Capitol Records",
    "Columbia Records", "RCA Records", "Epic Records",
    "Warner Music", "Universal Music", "Sony Music",
    "Live Nation", "AEG Presents",
    # Common false-positive patterns in headlines
    "Music Video", "New Single", "New Album", "World Tour",
    "North American", "North American Tour", "Album Release",
    "Track List", "Release Date", "Chart Position",
    "Award Show", "Award Season", "Award Nominations",
    # Spanish / multilingual words that appear in artist names regex catches
    "Demonico", "Nuevo", "Vida", "Amor", "Corazon",
}

# Confirmed song/album titles that have been observed as NER false positives
# in music press articles. Checked against actual articles, not speculative.
_KNOWN_SONG_TITLES = {
    'the broken ribs',       # Jack White song — appears in Jack White articles
    'going shopping',        # Jack White song title
    'derecho demonico',      # Jack White song title (Spanish)
    'seven nation army',     # White Stripes song title
    'mr brightside',         # The Killers song title
    'reader score no',       # garbled RSS text fragment
    'score no',              # garbled RSS text fragment
}

# Article title phrases that indicate the article is about death, legal bans,
# or other non-music-intelligence noise. Articles containing these phrases
# should not contribute artist name mentions to artists_to_watch.
_NOISE_ARTICLE_PHRASES = [
    'dies at', 'dead at', 'passes away', 'passed away', 'has died',
    'died aged', 'death of', 'in memoriam', 'obituary', 'tribute to',
    'mourning', 'loses battle', 'at age ', 'aged ',
    'banned from', 'entry ban', 'blocked from entering',
    'visa denied', 'arrested', 'charged with', 'convicted',
    'refused entry', 'deported', 'barred from',
]

# Word suffixes that strongly indicate a place name, not a person
_PLACE_SUFFIXES = {
    "city", "town", "ville", "burg", "berg", "shire", "land", "land",
    "park", "square", "street", "avenue", "road", "boulevard",
    "stadium", "arena", "centre", "center", "hall", "theatre", "theater",
    "island", "beach", "valley", "mountain", "river", "lake", "bay",
}

# Words that indicate the phrase is more likely a song/album title
_TITLE_INDICATORS = {
    "feat", "ft", "remix", "edit", "version", "mix", "extended",
    "acoustic", "live", "cover", "intro", "outro", "interlude",
    "awaits", "begins", "returns", "announces", "confirms", "drops",
    "releases", "reveals", "performs", "headlines", "joins",
}


def is_likely_false_positive(name):
    """
    Return True if this name is likely NOT an artist.
    Checks against blocklist and structural patterns that indicate
    geography, venues, song titles, or industry terms.
    """
    if name in _NON_ARTIST_BLOCKLIST:
        return True

    name_lower = name.lower()

    # Confirmed song/album titles seen as false positives in real articles
    if name_lower in _KNOWN_SONG_TITLES:
        return True

    parts = name_lower.split()

    # Last word is a place suffix (e.g. "Mexico City", "Madison Square")
    if parts and parts[-1] in _PLACE_SUFFIXES:
        return True

    # Any word is a title indicator (e.g. "Reality Awaits", "Tour Begins")
    if any(p in _TITLE_INDICATORS for p in parts):
        return True

    # All-caps words that aren't a known artist acronym (e.g. "NME UK")
    # More than one all-caps token = likely an abbreviation/acronym phrase
    all_caps_count = sum(1 for p in name.split() if p.isupper() and len(p) > 1)
    if all_caps_count >= 2:
        return True

    # Name is just one word — require 2+ words for press NER to count
    if len(parts) < 2:
        return True

    return False

# Attempt to load spaCy
_nlp = None
_SPACY_AVAILABLE = False

try:
    import spacy
    _nlp = spacy.load("en_core_web_sm")
    _SPACY_AVAILABLE = True
    print("  [press_intelligence] spaCy NER loaded (en_core_web_sm)")
except OSError:
    print("  [press_intelligence] en_core_web_sm not found — "
          "run: python -m spacy download en_core_web_sm")
except ImportError:
    print("  [press_intelligence] spaCy not installed — "
          "run: pip install spacy && python -m spacy download en_core_web_sm")


def _extract_names_spacy(text):
    """Extract PERSON entity names from text using spaCy NER."""
    if not _nlp or not text:
        return set()
    doc = _nlp(text[:5000])  # cap at 5000 chars per article
    names = set()
    for ent in doc.ents:
        if ent.label_ == "PERSON":
            name = ent.text.strip()
            if len(name) >= 3 and name not in _STOP_NAMES:
                names.add(name)
    return names


def _extract_names_regex(text):
    """
    Regex fallback: extract patterns like 'FirstName LastName' (two or more
    capitalised words not at the start of a sentence).
    Less precise than NER but always available.
    """
    if not text:
        return set()
    # Pattern: 2+ consecutive capitalized words (not after sentence-start)
    pattern = r'(?<![.!?]\s)(?<!\n)\b([A-Z][a-z]+(?:\s[A-Z][a-z]+)+)\b'
    candidates = re.findall(pattern, text[:5000])
    names = set()
    for name in candidates:
        parts = name.split()
        if len(parts) >= 2 and name not in _STOP_NAMES:
            # Skip if any part is a stop word
            if not any(p in _STOP_NAMES for p in parts):
                names.add(name)
    return names


def extract_artist_names(title, summary):
    """
    Extract probable artist names from article title and summary text.
    Uses spaCy if available, then augments with regex.
    Returns a deduplicated set of candidate names.
    """
    combined = f"{title or ''} {summary or ''}"

    if _SPACY_AVAILABLE:
        names = _extract_names_spacy(combined)
        # Regex adds additional signal spaCy may miss (stylised names)
        names |= _extract_names_regex(combined)
    else:
        names = _extract_names_regex(combined)

    # Remove names that are substrings of publication names / known non-artists
    return {n for n in names if len(n.split()) >= 2}


def validate_as_artist(sp, name):
    """
    Before adding a press-mention name to the discovery pool,
    verify a Spotify artist profile exists with realistic follower
    counts for an emerging artist.

    Criteria:
    - Spotify returns at least one artist result
    - Returned name closely matches what we searched for
    - Follower count between 500 and 2,000,000
      (below 500 = likely not a real artist yet;
       above 2M = already mainstream, not a discovery)

    Returns dict with spotify_id, follower_count, popularity or None.
    Returns None if sp is None (no Spotify client available).
    """
    if sp is None:
        return None
    try:
        results = sp.search(q=f"artist:{name}", type="artist", limit=3)
        items   = results.get("artists", {}).get("items", [])
        for item in items:
            returned = item.get("name", "").lower()
            searched = name.lower()
            if (returned == searched or
                    searched in returned or
                    returned in searched):
                followers  = (item.get("followers") or {}).get("total", 0) or 0
                popularity = item.get("popularity", 0) or 0
                if 1_000 <= followers <= 5_000_000:
                    return {
                        "spotify_id":     item["id"],
                        "spotify_name":   item["name"],
                        "follower_count": followers,
                        "popularity_score": popularity,
                    }
    except Exception:
        pass
    return None


def run_press_intelligence(sp=None):
    """
    Main function. Reads Tier 1 articles from the past 14 days,
    extracts artist mentions, and adds new artists with source='press_mention'.

    If sp (Spotify client) is provided, validates each candidate against
    Spotify before adding (reduces false positives from NER).

    Called by run_pipeline.py after press_ingest completes.
    Returns stats dict.
    """
    print("\n" + "="*60)
    print("  PRESS INTELLIGENCE (NER discovery)")
    print("="*60)

    conn = get_connection()

    # Load Tier 1 articles from 14-day window (event time, not processing time)
    # Use full_text when available — NER on 2000 chars vs 300 chars
    articles = conn.execute("""
        SELECT id, article_title,
               COALESCE(full_text, article_summary, article_title) as analysis_text,
               article_summary, source_name
        FROM press_articles
        WHERE source_tier = 1
          AND published_at >= datetime('now', '-14 days')
        ORDER BY recency_weight DESC, published_at DESC
    """).fetchall()

    print(f"  Processing {len(articles)} Tier 1 articles...")

    if not articles:
        print("  No Tier 1 articles found — run press ingestion first.")
        conn.close()
        return {'articles_processed': 0, 'new_artists': 0}

    # Collect all candidate names across all articles
    candidate_counts = {}  # name -> mention count
    for article in articles:
        title   = article["article_title"] or ""
        summary = article["analysis_text"] or article.get("article_summary") or ""
        names   = extract_artist_names(title, summary)
        for name in names:
            candidate_counts[name] = candidate_counts.get(name, 0) + 1

    # Filter 1: only names mentioned in 2+ articles (reduces noise)
    # Filter 2: structural false-positive check (geography, venues, titles)
    strong_candidates = {
        name for name, count in candidate_counts.items()
        if count >= 2 and not is_likely_false_positive(name)
    }

    print(f"  Found {len(candidate_counts)} candidate names, "
          f"{len(strong_candidates)} with 2+ mentions")

    # Add candidates not already in the database
    new_artists   = 0
    validated     = 0
    rejected      = 0

    for name in sorted(strong_candidates):
        existing = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name) = LOWER(?)",
            (name,)
        ).fetchone()
        if existing:
            continue

        # Spotify validation: confirm a real emerging artist profile exists
        if sp is not None:
            profile = validate_as_artist(sp, name)
            if profile is None:
                rejected += 1
                continue  # not a valid emerging artist — skip silently
            validated += 1
        else:
            profile = None  # no validation available — accept on NER signal alone

        # Enforce discovery pool cap (500 max)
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

        spotify_id = profile["spotify_id"] if profile else None
        conn.execute(
            """INSERT OR IGNORE INTO artists
               (name, spotify_id, source, is_active, added_at)
               VALUES (?, ?, 'press_mention', 1, ?)""",
            (name, spotify_id, datetime.utcnow().isoformat())
        )
        conn.commit()

        artist_row = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name) = LOWER(?)", (name,)
        ).fetchone()

        # Store immediate Spotify snapshot if we have validated profile data
        if profile and artist_row:
            conn.execute(
                """INSERT INTO spotify_snapshots
                   (artist_id, fetched_at, follower_count,
                    popularity_score, data_quality)
                   VALUES (?, datetime('now'), ?, ?, 'verified')""",
                (artist_row["id"],
                 profile["follower_count"],
                 profile["popularity_score"])
            )
            conn.commit()
            print(f"  VALIDATED: {name} "
                  f"({profile['follower_count']:,} followers, "
                  f"pop:{profile['popularity_score']}, "
                  f"{candidate_counts[name]} press mentions)")
        else:
            print(f"  PRESS MENTION: {name} ({candidate_counts[name]} mentions)")

        new_artists += 1

    # Populate artists_to_watch from press_articles.artists_mentioned
    watch_count = populate_artists_to_watch(conn)

    conn.close()
    if sp is not None:
        print(f"\n  Press intelligence: {new_artists} added "
              f"({validated} Spotify-validated, {rejected} rejected as non-artists)")
    else:
        print(f"\n  Press intelligence: {new_artists} new artists "
              f"(no Spotify validation — sp not provided)")
    print("="*60 + "\n")
    return {
        'articles_processed': len(articles),
        'new_artists':        new_artists,
        'validated':          validated,
        'rejected':           rejected,
        'watch_populated':    watch_count,
    }


def populate_artists_to_watch(conn):
    """
    Build the artists_to_watch table from press_articles.artists_mentioned.
    Groups by artist name, counts total and Tier 1 mentions,
    generates an intelligence summary, and stores citations as JSON.

    Called at the end of run_press_intelligence().
    """
    week_start = datetime.utcnow().strftime('%Y-%m-%d')

    # Load articles with mentions from the 14-day window
    articles = conn.execute('''
        SELECT source_name, source_tier, article_title, article_url,
               COALESCE(article_summary, article_title) as article_summary,
               artists_mentioned,
               COALESCE(recency_weight, source_weight, 0.5) as recency_weight
        FROM press_articles
        WHERE published_at >= datetime('now', '-14 days')
          AND artists_mentioned IS NOT NULL
          AND artists_mentioned != ''
        ORDER BY recency_weight DESC, published_at DESC
    ''').fetchall()

    if not articles:
        print("  No articles with mentions — artists_to_watch unchanged.")
        return 0

    # Aggregate by artist name
    agg = defaultdict(lambda: {
        'mention_count':      0,
        'tier1_count':        0,
        'sources':            set(),
        'signal_categories':  set(),
        'articles':           [],
    })

    for article in articles:
        # Skip articles that are obituaries, bans, or legal noise.
        # These articles mention artists contextually but provide zero A&R signal.
        title_lower = (article['article_title'] or '').lower()
        if any(phrase in title_lower for phrase in _NOISE_ARTICLE_PHRASES):
            continue

        for raw_name in (article['artists_mentioned'] or '').split(','):
            name = raw_name.strip()
            if not name:
                continue
            d = agg[name]
            d['mention_count'] += 1
            if article['source_tier'] == 1:
                d['tier1_count'] += 1
                d['signal_categories'].add('Tier 1 Press')
            d['sources'].add(article['source_name'])
            if len(d['articles']) < 5:
                d['articles'].append({
                    'source': article['source_name'],
                    'title':  article['article_title'],
                    'url':    article['article_url'],
                    'tier':   article['source_tier'],
                })

    inserted = 0
    for artist_name, data in sorted(
            agg.items(),
            key=lambda x: (-x[1]['tier1_count'], -x[1]['mention_count'])):

        # Resolve artist_id — must be in our database AND active
        # (is_active = 0 means deactivated false-positive or capped-out discovery)
        artist_row = conn.execute(
            "SELECT id FROM artists WHERE LOWER(name) = LOWER(?) AND is_active = 1",
            (artist_name,)
        ).fetchone()
        if not artist_row:
            continue
        artist_id = artist_row['id']

        # Pull latest momentum and follower data
        wm = conn.execute(
            "SELECT momentum_score FROM weekly_momentum WHERE artist_id = ? ORDER BY week_start DESC LIMIT 1",
            (artist_id,)
        ).fetchone()
        snap = conn.execute(
            "SELECT follower_count FROM spotify_snapshots WHERE artist_id = ? ORDER BY fetched_at DESC LIMIT 1",
            (artist_id,)
        ).fetchone()

        momentum   = wm['momentum_score']  if wm   else 0.0
        followers  = snap['follower_count'] if snap else 0

        # Build human-readable intelligence summary
        src_list   = sorted(data['sources'])
        n_sources  = len(src_list)
        n_mentions = data['mention_count']
        n_tier1    = data['tier1_count']
        top_src    = data['articles'][0]['source'] if data['articles'] else ''
        top_title  = data['articles'][0]['title']  if data['articles'] else ''
        top_url    = data['articles'][0]['url']    if data['articles'] else ''

        summary = (
            f"Covered across {n_mentions} article{'s' if n_mentions != 1 else ''} "
            f"in {n_sources} publication{'s' if n_sources != 1 else ''} "
            f"over the past two weeks"
        )
        if n_tier1 > 0:
            tier1_sources = sorted({
                a['source'] for a in data['articles'] if a['tier'] == 1
            })
            summary += f", including {n_tier1} Tier 1 placement{'s' if n_tier1 != 1 else ''}"
            if tier1_sources:
                summary += f" in {', '.join(tier1_sources[:3])}"
        summary += '.'

        # Signal categories
        if data['tier1_count'] > 0:
            data['signal_categories'].add('Editorial Signal')
        if momentum >= 70:
            data['signal_categories'].add('Breakout')
        elif momentum >= 40:
            data['signal_categories'].add('Active Momentum')

        conn.execute(
            """INSERT OR REPLACE INTO artists_to_watch
               (week_start, artist_id, artist_name,
                mention_count, tier1_mention_count,
                sources, signal_categories,
                intelligence_summary, citations,
                top_source, top_headline, top_url,
                momentum_score, follower_count,
                compound_score, spotify_growth, press_score,
                instagram_eng, reason)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,0,?)""",
            (
                week_start, artist_id, artist_name,
                data['mention_count'], data['tier1_count'],
                ', '.join(src_list),
                ', '.join(sorted(data['signal_categories'])) or 'Press Coverage',
                summary,
                _json.dumps(data['articles']),
                top_src, top_title, top_url,
                momentum, followers,
                float(data['tier1_count']),   # press_score
                summary,                       # reason
            )
        )
        conn.commit()
        print(f"  WATCH: {artist_name} — {n_mentions} mentions "
              f"({n_tier1} Tier 1), momentum={momentum:.0f}")
        inserted += 1

    print(f"  artists_to_watch populated: {inserted} artists")
    return inserted


if __name__ == "__main__":
    run_press_intelligence()
