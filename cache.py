import json
import time
import hashlib
from pathlib import Path

# The cache is just a JSON file stored next to this script
CACHE_FILE = Path(__file__).resolve().parent / "query_cache.json"

# Cached answers expire after 1 hour (so "this month" data does not get too old)
CACHE_TTL_SECONDS = 60 * 60


def make_key(question: str, db_type: str) -> str:
    """Same question + same database = same key."""
    clean_question = " ".join(question.lower().split())  # ignore extra spaces / capital letters
    text = f"{db_type}|{clean_question}"
    return hashlib.md5(text.encode()).hexdigest()


def load_cache() -> dict:
    if not CACHE_FILE.exists():
        return {}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}  # if the file is broken, start with an empty cache


def get_from_cache(question: str, db_type: str):
    """Returns the saved result dict, or None if not found / expired."""
    cache = load_cache()
    entry = cache.get(make_key(question, db_type))
    if not entry:
        return None
    if time.time() - entry["saved_at"] > CACHE_TTL_SECONDS:
        return None
    return entry["data"]


def save_to_cache(question: str, db_type: str, data: dict):
    cache = load_cache()
    cache[make_key(question, db_type)] = {
        "question": question,
        "db_type": db_type,
        "saved_at": time.time(),
        "data": data,
    }
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, default=str)
