"""Daily per-account limits on AI-backed features.

Every Cue message, voice transcription, episode and research request uses the shared Gemini
quota, and anyone can sign up. These caps keep one account from using it all. Limits can be
changed with environment variables (e.g. LIMIT_EPISODES_PER_DAY=20) or app config DAILY_LIMITS.
"""

import os
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import current_app, jsonify, request
from sqlalchemy.exc import IntegrityError

from backend.auth import get_current_user
from backend.extensions import db
from backend.models import UsageCounter

DEFAULT_LIMITS = {
    "episodes": 10,   # podcast episodes (daily briefings and deep-dive podcasts)
    "research": 20,   # deep-dive research and articles
    "cue": 200,       # Cue messages and questions
    "voice": 800,     # voice transcriptions, including live previews while talking
}
LABELS = {
    "episodes": "episodes",
    "research": "deep dives",
    "cue": "Cue messages",
    "voice": "voice requests",
}


def limits() -> dict:
    out = {}
    overrides = current_app.config.get("DAILY_LIMITS") or {}
    for kind, default in DEFAULT_LIMITS.items():
        env = os.getenv(f"LIMIT_{kind.upper()}_PER_DAY", "").strip()
        out[kind] = int(overrides.get(kind, env or default))
    return out


def _today():
    return datetime.now(timezone.utc).date()


def seconds_until_reset() -> int:
    now = datetime.now(timezone.utc)
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    return int((tomorrow - now).total_seconds())


def usage_today(user_id: int) -> dict:
    rows = UsageCounter.query.filter_by(user_id=user_id, day=_today()).all()
    used = {r.kind: r.count for r in rows}
    return {kind: {"used": used.get(kind, 0), "limit": lim} for kind, lim in limits().items()}


def try_consume(user_id: int, kind: str) -> bool:
    """Count one request; False if today's limit is already reached."""
    limit = limits().get(kind)
    if limit is None:
        return True
    for _ in range(2):  # retry once if two requests create today's row at the same moment
        try:
            row = UsageCounter.query.filter_by(user_id=user_id, day=_today(), kind=kind).first()
            if row is None:
                row = UsageCounter(user_id=user_id, day=_today(), kind=kind, count=0)
                db.session.add(row)
            if row.count >= limit:
                return False
            row.count += 1
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
    return True  # never block someone because of a counting hiccup


def _reset_label() -> str:
    hours = max(1, round(seconds_until_reset() / 3600))
    return f"in about {hours} hour{'s' if hours != 1 else ''}"


def daily_limit(kind: str):
    """Route decorator (place it below @login_required)."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_current_user()
            if user and not try_consume(user.id, kind):
                if kind == "voice" and request.form.get("partial") == "1":
                    return jsonify({"transcript": "", "partial": True})
                lim = limits()[kind]
                return (
                    jsonify(
                        {
                            "error": f"You've used today's {lim} {LABELS[kind]}. It resets {_reset_label()}.",
                            "limit_reached": True,
                            "kind": kind,
                        }
                    ),
                    429,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator
