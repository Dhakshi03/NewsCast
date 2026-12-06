import json
from flask import Blueprint, jsonify, request
from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import UserPreference

preferences_bp = Blueprint("preferences", __name__, url_prefix="/api/preferences")

AVAILABLE_TOPICS = [
    "Technology",
    "Artificial Intelligence",
    "Cybersecurity",
    "Science",
    "Business and Finance",
    "Politics",
    "World Affairs",
    "India News",
    "Sports",
    "Entertainment",
    "Health",
    "Environment",
    "Startups",
]

AVAILABLE_VOICES = [
    {
        "id": "en-US-AndrewNeural",
        "name": "Andrew",
        "accent": "US English",
        "gender": "Male",
        "description": "Warm, articulate news anchor cadence",
    },
    {
        "id": "en-US-AriaNeural",
        "name": "Aria",
        "accent": "US English",
        "gender": "Female",
        "description": "Crisp, engaging conversational host",
    },
    {
        "id": "en-GB-RyanNeural",
        "name": "Ryan",
        "accent": "British English",
        "gender": "Male",
        "description": "Measured editorial & global affairs tone",
    },
    {
        "id": "en-GB-SoniaNeural",
        "name": "Sonia",
        "accent": "British English",
        "gender": "Female",
        "description": "Clear, composed documentary narrator",
    },
    {
        "id": "en-IN-PrabhatNeural",
        "name": "Prabhat",
        "accent": "Indian English",
        "gender": "Male",
        "description": "Clear, confident India & global briefing host",
    },
    {
        "id": "en-IN-NeerjaNeural",
        "name": "Neerja",
        "accent": "Indian English",
        "gender": "Female",
        "description": "Natural, expressive news storyteller",
    },
]

NARRATION_STYLES = [
    "Conversational",
    "Executive Briefing",
    "Investigative",
    "Accessible & Simple",
]

LANGUAGES = [
    "English",
    "English (UK)",
    "English (India)",
]


def serialize_preferences(pref: UserPreference) -> dict:
    try:
        topics = json.loads(pref.topics_json or "[]")
    except json.JSONDecodeError:
        topics = []
    try:
        geo = json.loads(pref.geo_coverage_json or "{}")
    except json.JSONDecodeError:
        geo = {"cities": [], "states": [], "countries": ["Worldwide"], "worldwide": True}
    try:
        excluded = json.loads(pref.excluded_topics_json or "[]")
    except json.JSONDecodeError:
        excluded = []

    return {
        "topics": topics,
        "geo_coverage": {
            "cities": geo.get("cities", []),
            "states": geo.get("states", []),
            "countries": geo.get("countries", []),
            "worldwide": bool(geo.get("worldwide", True)),
        },
        "podcast_duration_minutes": pref.podcast_duration_minutes,
        "preferred_voice": pref.preferred_voice,
        "preferred_language": pref.preferred_language,
        "narration_style": pref.narration_style,
        "news_freshness_hours": pref.news_freshness_hours,
        "excluded_topics": excluded,
        "updated_at": pref.updated_at.isoformat() if pref.updated_at else None,
    }


def get_or_create_preference(user_id: int) -> UserPreference:
    pref = UserPreference.query.filter_by(user_id=user_id).first()
    if not pref:
        pref = UserPreference(user_id=user_id)
        db.session.add(pref)
        db.session.commit()
    return pref


@preferences_bp.route("", methods=["GET"])
@login_required
def get_preferences():
    user = get_current_user()
    pref = get_or_create_preference(user.id)
    return jsonify(
        {
            "preferences": serialize_preferences(pref),
            "options": {
                "topics": AVAILABLE_TOPICS,
                "voices": AVAILABLE_VOICES,
                "narration_styles": NARRATION_STYLES,
                "languages": LANGUAGES,
                "duration_presets": [3, 5, 10, 15],
            },
        }
    )


@preferences_bp.route("", methods=["PUT"])
@login_required
def update_preferences():
    user = get_current_user()
    pref = get_or_create_preference(user.id)
    data = request.get_json(silent=True) or {}

    if "topics" in data:
        topics = [str(t).strip() for t in (data.get("topics") or []) if str(t).strip()]
        if not topics:
            return jsonify({"error": "Select at least one topic"}), 400
        pref.topics_json = json.dumps(topics)

    if "geo_coverage" in data:
        geo = data.get("geo_coverage") or {}
        normalized_geo = {
            "cities": [str(x).strip() for x in (geo.get("cities") or []) if str(x).strip()],
            "states": [str(x).strip() for x in (geo.get("states") or []) if str(x).strip()],
            "countries": [str(x).strip() for x in (geo.get("countries") or []) if str(x).strip()],
            "worldwide": bool(geo.get("worldwide", False)),
        }
        if not any(
            [
                normalized_geo["cities"],
                normalized_geo["states"],
                normalized_geo["countries"],
                normalized_geo["worldwide"],
            ]
        ):
            normalized_geo["worldwide"] = True
        pref.geo_coverage_json = json.dumps(normalized_geo)

    if "podcast_duration_minutes" in data:
        try:
            dur = int(data["podcast_duration_minutes"])
        except (TypeError, ValueError):
            return jsonify({"error": "Podcast duration must be a number of minutes"}), 400
        if dur < 1 or dur > 45:
            return jsonify({"error": "Podcast duration must be between 1 and 45 minutes"}), 400
        pref.podcast_duration_minutes = dur

    if "preferred_voice" in data:
        voice = str(data["preferred_voice"]).strip()
        valid_ids = {v["id"] for v in AVAILABLE_VOICES}
        if voice and voice not in valid_ids:
            return jsonify({"error": "Unsupported voice selected"}), 400
        if voice:
            pref.preferred_voice = voice

    if "preferred_language" in data:
        lang = str(data["preferred_language"]).strip()
        if lang:
            pref.preferred_language = lang

    if "narration_style" in data:
        style = str(data["narration_style"]).strip()
        if style:
            pref.narration_style = style

    if "news_freshness_hours" in data:
        try:
            hours = int(data["news_freshness_hours"])
        except (TypeError, ValueError):
            return jsonify({"error": "News freshness must be an integer number of hours"}), 400
        if hours < 6 or hours > 168:
            return jsonify({"error": "News freshness must be between 6 and 168 hours"}), 400
        pref.news_freshness_hours = hours

    if "excluded_topics" in data:
        excluded = [str(t).strip() for t in (data.get("excluded_topics") or []) if str(t).strip()]
        pref.excluded_topics_json = json.dumps(excluded)

    if data.get("complete_onboarding"):
        user.onboarding_completed = True

    db.session.commit()
    return jsonify(
        {
            "preferences": serialize_preferences(pref),
            "user": user.to_dict(),
        }
    )

