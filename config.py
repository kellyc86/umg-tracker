"""
config.py - Central configuration for UMG Artist Tracker
All secrets load from .env - never hardcode credentials here.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# Find and load .env from project root
PROJECT_ROOT = Path(__file__).parent
ENV_PATH = PROJECT_ROOT / ".env"

# Load .env file - this will look in the project directory
load_dotenv(ENV_PATH)

# Also try to load from current working directory as fallback
load_dotenv()

# Spotify credentials
SPOTIFY_CLIENT_ID     = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")

# News API (optional)
NEWS_API_KEY = os.getenv("NEWS_API_KEY", "")

# SendGrid for email delivery
SENDGRID_API_KEY   = os.getenv("SENDGRID_API_KEY", "")
EMAIL_FROM_ADDRESS = os.getenv("EMAIL_FROM", "noreply@umgtracker.com")
EMAIL_FROM_NAME    = os.getenv("EMAIL_FROM_NAME", "UMG Artist Tracker")

# Database paths
BASE_DIR     = str(PROJECT_ROOT)
DB_PATH      = os.path.join(BASE_DIR, "database", "staging.db")
PARQUET_DIR  = os.path.join(BASE_DIR, "database", "parquet")

# Markets tracked for regional top-10
SPOTIFY_MARKETS = {
    "UK":   "GB",
    "USA":  "US",
    "EU":   "DE",   # Germany as EU proxy
    "Asia": "JP",
}

# Virality thresholds (tunable)
BREAKOUT_GROWTH_PCT   = 15    # % weekly listener growth = breakout flag
BREAKOUT_MAX_LISTENERS = 2_000_000  # only flag artists below this ceiling

# Momentum score weights
WEIGHT_SPOTIFY    = 0.60
WEIGHT_INSTAGRAM  = 0.30
WEIGHT_NEWS       = 0.10
