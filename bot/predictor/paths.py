"""Filesystem layout for bot3. Runtime state lives in bot/bot3/ (published as botstate/bot3/)."""
import os
PRED_DIR = os.path.dirname(os.path.abspath(__file__))
BOT = os.path.dirname(PRED_DIR)                 # .../bot
STATE = os.path.join(BOT, "bot3")               # runtime + published as botstate/bot3/
DATA_DB = os.path.join(BOT, "data", "collector.db")
SEED_DIR = os.path.join(PRED_DIR, "seed")
LOG_DIR = os.path.join(BOT, "logs")
LIVE_FILE = os.path.join(BOT, "live.json")
WATCHLIST_FILE = os.path.join(BOT, "watchlist.json")
LOCK_FILE = os.path.join(STATE, ".run.lock")
PRED_DB = os.path.join(STATE, "predictions.db")
STATUS_FILE = os.path.join(STATE, "status.json")
METRICS_FILE = os.path.join(STATE, "metrics.json")
SIGNALS_FILE = os.path.join(STATE, "signals.json")
PATTERNS_FILE = os.path.join(STATE, "patterns.json")
RECENT_FILE = os.path.join(STATE, "recent.json")
MODEL_FILE = os.path.join(STATE, "model.json")
SKLEARN_FILE = os.path.join(STATE, "model.joblib")
PROMOTIONS_FILE = os.path.join(STATE, "promotions.jsonl")

def ensure():
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
