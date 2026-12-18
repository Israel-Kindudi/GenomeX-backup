"""
Progress persistence with time tracking, per-item comments, and a notes journal.
"""

import json
import os
from datetime import datetime
from pathlib import Path

PROGRESS_FILE = "progress.json"


def _default_state():
    return {
        "items": {},        # {item_id: {done, started_at, completed_at, duration_seconds, comment}}
        "kpis": {},         # {kpi_key: {current, updated}}
        "phases": {},       # reserved for future
        "notes": {},        # {timestamp: {text, tags, category}}
    }


def load_progress():
    if not os.path.exists(PROGRESS_FILE):
        return _default_state()
    try:
        with open(PROGRESS_FILE) as f:
            data = json.load(f)
        # Ensure keys exist
        for k, v in _default_state().items():
            data.setdefault(k, v)
        return data
    except Exception:
        return _default_state()


def save_progress(data):
    with open(PROGRESS_FILE, 'w') as f:
        json.dump(data, f, indent=2, default=str)


# ---------------------------------------------------------------------------
# ITEM STATE
# ---------------------------------------------------------------------------
def start_item(data, item_id):
    """Mark an item as started (but not done)."""
    item = data['items'].setdefault(item_id, {})
    item['started_at'] = datetime.now().isoformat()
    item['done'] = False
    return item


def complete_item(data, item_id):
    """Mark an item as done and record duration if it was started."""
    item = data['items'].setdefault(item_id, {})
    item['done'] = True
    item['completed_at'] = datetime.now().isoformat()

    if item.get('started_at'):
        try:
            started = datetime.fromisoformat(item['started_at'])
            completed = datetime.fromisoformat(item['completed_at'])
            item['duration_seconds'] = int((completed - started).total_seconds())
        except Exception:
            pass

    return item


def uncomplete_item(data, item_id):
    """Revert an item to not-done. Keep the historical timings but reset done flag."""
    item = data['items'].setdefault(item_id, {})
    item['done'] = False
    item['completed_at'] = None
    return item


def set_item_comment(data, item_id, comment):
    """Attach a personal comment to an item."""
    item = data['items'].setdefault(item_id, {})
    item['comment'] = comment
    item['comment_updated'] = datetime.now().isoformat()
    return item


def get_item(data, item_id):
    return data['items'].get(item_id, {})


def item_duration(item):
    """Return duration in seconds (measured or live)."""
    if item.get('duration_seconds') is not None:
        return item['duration_seconds']
    if item.get('started_at') and not item.get('done'):
        try:
            started = datetime.fromisoformat(item['started_at'])
            return int((datetime.now() - started).total_seconds())
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# NOTES
# ---------------------------------------------------------------------------
def add_note(data, text, tags=None, category="general"):
    ts = datetime.now().isoformat()
    data['notes'][ts] = {
        'text': text.strip(),
        'tags': tags or [],
        'category': category,
    }
    return ts


def delete_note(data, ts):
    if ts in data['notes']:
        del data['notes'][ts]


# ---------------------------------------------------------------------------
# TIME HELPERS
# ---------------------------------------------------------------------------
def format_duration(seconds):
    """Human-readable duration."""
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    return f"{hours}h {minutes}m"


def total_time_on_roadmap(data):
    """Sum all measured durations."""
    total = 0
    for item in data['items'].values():
        if item.get('duration_seconds'):
            total += item['duration_seconds']
    return total