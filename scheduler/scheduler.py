"""
scheduler/scheduler.py

Runs the pipeline on a schedule.
Start this once and leave it running in the background.

Schedules:
  - Prototype: every 30 minutes (for testing layout today)
  - Daily:     every day at 08:00 UTC
  - Weekly:    every Monday at 08:00 UTC

Usage:
  python scheduler/scheduler.py --schedule prototype
  python scheduler/scheduler.py --schedule daily
  python scheduler/scheduler.py --schedule weekly
"""
import sys, os, argparse
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from run_pipeline import run_full_pipeline
from datetime import datetime

scheduler = BlockingScheduler(timezone="UTC")

def pipeline_prototype():
    print(f"\n[{datetime.utcnow().strftime('%H:%M:%S')}] Scheduler: firing prototype run")
    run_full_pipeline(mode="prototype")

def pipeline_daily():
    print(f"\n[{datetime.utcnow().strftime('%H:%M:%S')}] Scheduler: firing daily run")
    run_full_pipeline(mode="daily")

def pipeline_weekly():
    print(f"\n[{datetime.utcnow().strftime('%H:%M:%S')}] Scheduler: firing weekly run")
    run_full_pipeline(mode="weekly")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--schedule", default="prototype",
                        choices=["prototype", "daily", "weekly"])
    args = parser.parse_args()

    if args.schedule == "prototype":
        # Fire every 30 minutes — for testing email layout today
        scheduler.add_job(
            pipeline_prototype,
            trigger=IntervalTrigger(minutes=30),
            id="prototype_run",
            next_run_time=datetime.utcnow(),  # run immediately on start
        )
        print("Scheduler running: prototype mode — every 30 minutes")
        print("Press Ctrl+C to stop\n")

    elif args.schedule == "daily":
        # Fire every day at 08:00 UTC
        scheduler.add_job(
            pipeline_daily,
            trigger=CronTrigger(hour=8, minute=0),
            id="daily_run",
        )
        print("Scheduler running: daily mode — 08:00 UTC every day")
        print("Press Ctrl+C to stop\n")

    elif args.schedule == "weekly":
        # Fire every Monday at 08:00 UTC
        scheduler.add_job(
            pipeline_weekly,
            trigger=CronTrigger(day_of_week="mon", hour=8, minute=0),
            id="weekly_run",
        )
        print("Scheduler running: weekly mode — Monday 08:00 UTC")
        print("Press Ctrl+C to stop\n")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("\nScheduler stopped cleanly.")
