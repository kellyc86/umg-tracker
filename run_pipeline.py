"""
run_pipeline.py - Master pipeline orchestrator

Usage:
  python run_pipeline.py --mode prototype   # run now + send test email
  python run_pipeline.py --mode daily       # run now + send daily email
  python run_pipeline.py --mode weekly      # run now + send weekly email
  python run_pipeline.py --ingest-only      # just collect data, no email
  python run_pipeline.py --email-only       # just send email from existing data

This is the single entry point for the whole pipeline.
"""
import sys, os, argparse

# Windows: force UTF-8 stdout so Unicode chars in artist names don't crash
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database.db import initialise_database, get_connection
from pipeline.ingest.spotify_ingest import run_spotify_ingestion, get_spotify_client
from pipeline.ingest.instagram_ingest import run_instagram_ingestion
from pipeline.ingest.press_ingest import run_press_ingestion
from pipeline.transform.compute_momentum import run_transform
from pipeline.transform.press_intelligence import run_press_intelligence
from datetime import datetime
import os
from dotenv import load_dotenv
load_dotenv()


def run_full_pipeline(mode="prototype", send_email=False):
    """
    Full pipeline run.

    Step order (V1 — email disabled by default):
      1. Spotify ingestion + editorial discovery (playlist_tracks)
      2. Chart ingestion (Apple Music RSS + Billboard)
      3. Instagram ingestion
      4. Press ingestion (16 publications, 14-day window)
      5. Press intelligence (NER artist discovery from Tier 1 articles)
      6. Momentum computation
      7. Email send (only if send_email=True)

    Email is OFF in V1 (prototype). Enable with --email flag when
    SendGrid credentials are confirmed working.
    """
    start      = datetime.utcnow()
    started_at = start.isoformat()

    print("\n" + "="*60)
    print("  UMG ARTIST TRACKER - PIPELINE RUN")
    print(f"  Mode: {mode.upper()}")
    print(f"  Email: {'ON' if send_email else 'OFF (V1 default)'}")
    print(f"  Started: {start.strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print("="*60)

    # 1. Ensure database exists with latest schema
    initialise_database()

    # Create pipeline run record
    conn = get_connection()
    conn.execute(
        """INSERT INTO pipeline_runs (started_at, mode, status)
           VALUES (?, ?, 'running')""",
        (started_at, mode)
    )
    conn.commit()
    run_id = conn.execute(
        "SELECT id FROM pipeline_runs WHERE started_at = ?", (started_at,)
    ).fetchone()["id"]
    conn.close()

    errors_count = 0
    spotify_success = 0
    instagram_success = 0
    articles_collected = 0
    chart_entries_stored = 0
    new_chart_entrants = 0
    emails_sent = 0

    # STEP 1 — Spotify ingestion (includes editorial playlist discovery)
    try:
        result = run_spotify_ingestion()
        if isinstance(result, dict):
            spotify_success = result.get('success_count', 0)
    except Exception as e:
        print(f"  WARNING: Spotify ingestion failed: {e}")
        errors_count += 1

    # STEP 2 — Chart ingestion (Apple Music RSS + Billboard Playwright)
    print("\n-- Chart Ingestion -------------------------------------------")
    try:
        from pipeline.ingest.charts_ingest import run_charts_ingestion
        result = run_charts_ingestion()
        if isinstance(result, dict):
            chart_entries_stored = result.get('total_entries', 0)
            new_chart_entrants   = result.get('new_entrants', 0)
    except Exception as e:
        print(f"  WARNING: Chart ingestion failed: {e}")
        print("  Pipeline continues without chart data.")
        errors_count += 1

    # STEP 3 — Instagram ingestion
    try:
        result = run_instagram_ingestion()
        if isinstance(result, dict):
            instagram_success = result.get('success_count', 0)
    except Exception as e:
        print(f"  WARNING: Instagram ingestion failed: {e}")
        errors_count += 1

    # STEP 4 — Press ingestion (16 publications, 14-day event-time window)
    try:
        result = run_press_ingestion()
        if isinstance(result, dict):
            articles_collected = result.get('articles_stored', 0)
    except Exception as e:
        print(f"  WARNING: Press ingestion failed: {e}")
        errors_count += 1

    # STEP 5 — Press intelligence (NER artist discovery, Spotify-validated)
    try:
        sp = None
        try:
            sp = get_spotify_client()
        except Exception:
            pass  # no credentials — validation skipped
        run_press_intelligence(sp=sp)
    except Exception as e:
        print(f"  WARNING: Press intelligence failed: {e}")
        errors_count += 1

    # STEP 6 — Compute momentum scores
    try:
        run_transform()
    except Exception as e:
        print(f"  WARNING: Transform failed: {e}")
        errors_count += 1

    # STEP 7 — Email send (disabled in V1 — enable with --email flag)
    if send_email:
        try:
            from email_service.send_digest import run_email_send
            result = run_email_send(mode=mode)
            if isinstance(result, dict):
                emails_sent = result.get('sent_count', 0)
        except Exception as e:
            print(f"  WARNING: Email send failed: {e}")
            errors_count += 1
    else:
        print("\n  Email: skipped (V1 prototype — use --email flag to enable)")

    # Update pipeline run record
    completed_at = datetime.utcnow().isoformat()
    conn = get_connection()
    artists_processed = conn.execute(
        "SELECT COUNT(*) FROM artists WHERE is_active = 1"
    ).fetchone()[0]
    conn.execute(
        """UPDATE pipeline_runs
           SET completed_at = ?, status = 'completed',
               artists_processed = ?, spotify_success = ?,
               instagram_success = ?, articles_collected = ?,
               chart_entries_stored = ?, new_chart_entrants = ?,
               emails_sent = ?, errors_count = ?
           WHERE id = ?""",
        (
            completed_at, artists_processed, spotify_success,
            instagram_success, articles_collected,
            chart_entries_stored, new_chart_entrants,
            emails_sent, errors_count, run_id
        )
    )
    conn.commit()
    conn.close()

    elapsed = (datetime.utcnow() - start).seconds
    print("\n" + "="*60)
    print(f"  PIPELINE COMPLETE in {elapsed}s")
    print(f"  Artists processed: {artists_processed} | "
          f"Chart entries: {chart_entries_stored} | "
          f"New entrants: {new_chart_entrants}")
    print(f"  Press articles: {articles_collected} | Errors: {errors_count}")
    print("="*60 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="UMG Artist Tracker Pipeline")
    parser.add_argument("--mode", default="prototype",
                        choices=["prototype", "daily", "weekly", "daily-press"],
                        help="Pipeline mode (daily-press = press+charts only, no Spotify/IG)")
    parser.add_argument("--email", action="store_true",
                        help="Send email digest (disabled by default in V1)")
    parser.add_argument("--ingest-only", action="store_true",
                        help="Run ingestion and transform only - no email")
    parser.add_argument("--email-only", action="store_true",
                        help="Send email from existing data only")
    args = parser.parse_args()

    if args.mode == 'daily-press':
        # Fast daily mode: press + charts only (no Spotify, no Instagram)
        # Run Tue-Sun to keep press and chart data current between weekly runs
        print("\nMode: DAILY PRESS -- press + charts only (fast)")
        initialise_database()
        try:
            from pipeline.ingest.charts_ingest import run_charts_ingestion
            run_charts_ingestion()
        except Exception as e:
            print(f"  WARNING: Chart ingestion failed: {e}")
        run_press_ingestion()
        _sp = None
        try:
            _sp = get_spotify_client()
        except Exception:
            pass
        run_press_intelligence(sp=_sp)
        run_transform()
    elif args.ingest_only:
        initialise_database()
        run_spotify_ingestion()
        try:
            from pipeline.ingest.charts_ingest import run_charts_ingestion
            run_charts_ingestion()
        except Exception as e:
            print(f"  WARNING: Chart ingestion failed: {e}")
        run_instagram_ingestion()
        run_press_ingestion()
        _sp = None
        try:
            _sp = get_spotify_client()
        except Exception:
            pass
        run_press_intelligence(sp=_sp)
        run_transform()
    elif args.email_only:
        from email_service.send_digest import run_email_send
        run_email_send(mode=args.mode)
    else:
        run_full_pipeline(mode=args.mode, send_email=args.email)
