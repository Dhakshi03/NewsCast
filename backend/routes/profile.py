"""Profile page data: who you are, what you've listened to, and today's usage."""

from collections import Counter

from flask import Blueprint, jsonify, request

from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import DeepDiveSession, ListeningHistory, Podcast, PodcastSegment
from backend.services.podcast_script import SHORT_TOPIC_NAMES, STANDARD_TOPICS
from backend.usage import seconds_until_reset, usage_today

profile_bp = Blueprint("profile", __name__, url_prefix="/api/profile")


def _stats(user_id: int) -> dict:
    completed = Podcast.query.filter_by(user_id=user_id, status="completed")
    durations = {p.id: float(p.actual_duration_seconds or 0) for p in completed.all()}

    listened = 0.0
    for h in ListeningHistory.query.filter_by(user_id=user_id).all():
        full = durations.get(h.podcast_id, 0.0)
        listened += full if h.completed else min(float(h.position_seconds or 0), full or float("inf"))

    categories = Counter(
        c
        for (c,) in db.session.query(PodcastSegment.category)
        .join(Podcast, Podcast.id == PodcastSegment.podcast_id)
        .filter(Podcast.user_id == user_id, PodcastSegment.segment_type == "story")
        .all()
        if c in STANDARD_TOPICS
    )
    top = categories.most_common(1)[0][0] if categories else None

    return {
        "episodes": len(durations),
        "deep_dives": DeepDiveSession.query.filter_by(user_id=user_id).count(),
        "minutes_listened": round(listened / 60),
        "top_topic": SHORT_TOPIC_NAMES.get(top, top) if top else None,
    }


@profile_bp.route("", methods=["GET"])
@login_required
def get_profile():
    user = get_current_user()
    return jsonify(
        {
            "user": {
                **user.to_dict(),
                "sign_in": "Google" if user.google_identity else "Email",
            },
            "stats": _stats(user.id),
            "usage": usage_today(user.id),
            "usage_resets_in_seconds": seconds_until_reset(),
        }
    )


@profile_bp.route("", methods=["PATCH"])
@login_required
def update_profile():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    name = " ".join(str(data.get("name", "")).split())
    if not name:
        return jsonify({"error": "Please enter a name."}), 400
    user.name = name[:120]
    db.session.commit()
    return jsonify({"user": user.to_dict()})
