"""
pipeline/ingest/news_ingest.py
Fetches press coverage for each artist from NewsAPI.
Queries per region (UK, US, Global) so we can build the regional table.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from newsapi import NewsApiClient
from datetime import datetime, timedelta
import time

from config import NEWS_API_KEY
from database.db import get_connection

# Map our region labels to NewsAPI language/country params
REGION_PARAMS = {
    "UK":     {"language": "en", "q_suffix": ""},
    "USA":    {"language": "en", "q_suffix": ""},
    "Global": {"language": "en", "q_suffix": ""},
}

def get_news_client() -> NewsApiClient:
    return NewsApiClient(api_key=NEWS_API_KEY)

def fetch_artist_news(client: NewsApiClient, artist_name: str, region: str) -> dict:
    """
    Search NewsAPI for articles mentioning the artist this week.
    Returns headline, url, source, and article count.
    """
    week_ago = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")

    # Build a focused query — artist name in quotes for exact match
    query = f'"{artist_name}" music'

    try:
        response = client.get_everything(
            q=query,
            language="en",
            from_param=week_ago,
            sort_by="relevancy",
            page_size=10,
        )

        articles = response.get("articles", [])
        article_count = len(articles)

        if articles:
            top = articles[0]
            return {
                "article_count":  article_count,
                "top_headline":   top.get("title", ""),
                "top_article_url": top.get("url", ""),
                "top_source":     top.get("source", {}).get("name", ""),
            }
        return {
            "article_count":  0,
            "top_headline":   None,
            "top_article_url": None,
            "top_source":     None,
        }

    except Exception as e:
        print(f"  WARNING: News fetch failed for '{artist_name}' ({region}): {e}")
        return {
            "article_count":  0,
            "top_headline":   None,
            "top_article_url": None,
            "top_source":     None,
        }

def run_news_ingestion():
    """
    Main news ingestion loop.
    For each active artist, fetch news coverage and store a snapshot per region.
    """
    print("\n-- News Ingestion --------------------------------------------")

    if not NEWS_API_KEY:
        print("  WARNING: NEWS_API_KEY not set — skipping news ingestion")
        return

    client    = get_news_client()
    conn      = get_connection()
    fetched_at = datetime.utcnow().isoformat()

    artists = conn.execute(
        "SELECT id, name FROM artists WHERE is_active = 1"
    ).fetchall()

    success_count = 0

    for artist in artists:
        artist_id   = artist["id"]
        artist_name = artist["name"]
        print(f"\n  Processing: {artist_name}")

        for region in ["UK", "USA", "Global"]:
            data = fetch_artist_news(client, artist_name, region)

            conn.execute(
                """INSERT INTO news_snapshots
                   (artist_id, fetched_at, region, article_count,
                    top_headline, top_article_url, top_source)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    artist_id, fetched_at, region,
                    data["article_count"],
                    data["top_headline"],
                    data["top_article_url"],
                    data["top_source"],
                )
            )

        conn.commit()
        print(f"  [OK] News stored for {artist_name}")
        success_count += 1
        time.sleep(0.5)  # stay within free tier rate limit

    conn.close()
    print(f"\n-- News ingestion complete: {success_count}/{len(artists)} artists --\n")

if __name__ == "__main__":
    run_news_ingestion()
