"""
setup_demo.py - Run once to set up the database and add demo artists.

Usage:
  python setup_demo.py

This adds a demo subscriber and a set of UMG artists so you can
immediately run the pipeline and see a populated email.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database.db import (
    initialise_database, add_artist, add_subscriber, link_subscriber_to_artist, get_connection
)

# Artists to pre-load (change these to UMG artists you want to demo)
DEMO_ARTISTS = [
    {"name": "Taylor Swift",         "instagram_handle": "taylorswift"},
    {"name": "Billie Eilish",        "instagram_handle": "billieeilish"},
    {"name": "The Weeknd",           "instagram_handle": "theweeknd"},
    {"name": "Sabrina Carpenter",    "instagram_handle": "sabrinacarpenter"},
    {"name": "Chappell Roan",        "instagram_handle": "chappellroan"},
    {"name": "Olivia Rodrigo",       "instagram_handle": "oliviarodrigo"},
    {"name": "Charli XCX",           "instagram_handle": "charlixcx"},
    {"name": "SZA",                  "instagram_handle": "sza"},
    {"name": "Dua Lipa",             "instagram_handle": "dualipa"},
    {"name": "Post Malone",          "instagram_handle": "postmalone"},
]

# Your demo email - receives the test digest
DEMO_EMAIL = "ckprojectzz@gmail.com"

def setup():
    print("\n" + "="*60)
    print("  SETUP: UMG Artist Tracker Demo")
    print("="*60)

    initialise_database()

    # Clean up any test data
    conn = get_connection()

    # Remove test email subscribers
    conn.execute("DELETE FROM subscriber_artists WHERE subscriber_id IN (SELECT id FROM subscribers WHERE email = 'your.email@example.com')")
    conn.execute("DELETE FROM subscribers WHERE email = 'your.email@example.com'")

    # Clear old zero-value Spotify snapshots
    deleted = conn.execute("DELETE FROM spotify_snapshots WHERE follower_count = 0 AND popularity_score = 0").rowcount
    if deleted > 0:
        print(f"  Cleaned {deleted} zero-value Spotify snapshots")

    # Clear old momentum data to get fresh calculations
    conn.execute("DELETE FROM weekly_momentum")

    conn.commit()
    conn.close()
    print("  [OK] Database cleaned")

    # Add all demo artists
    artist_ids = []
    for a in DEMO_ARTISTS:
        aid = add_artist(
            name=a["name"],
            instagram_handle=a.get("instagram_handle"),
        )
        artist_ids.append(aid)
        print(f"  [OK] Artist added: {a['name']}")

    # Add demo subscriber and link to all artists
    sub_id = add_subscriber(DEMO_EMAIL)
    for aid in artist_ids:
        link_subscriber_to_artist(sub_id, aid)

    print(f"\n  [OK] Subscriber added: {DEMO_EMAIL}")
    print(f"  [OK] Linked to {len(artist_ids)} artists")
    print("\n  Setup complete. Now run:")
    print("    python run_pipeline.py --mode prototype")
    print("\n  This will collect data and send a test email immediately.")
    print("="*60 + "\n")

if __name__ == "__main__":
    setup()
