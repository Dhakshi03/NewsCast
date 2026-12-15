from flask import Blueprint, jsonify, request
from backend.usage import daily_limit
from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import AssistantConversation, DeepDiveSession
from backend.services.deep_dive_service import (
    ask_deep_dive_followup,
    create_deep_dive_session,
    generate_article_for_session,
    generate_podcast_for_session,
    serialize_deep_dive,
)

deep_dives_bp = Blueprint("deep_dives", __name__, url_prefix="/api/deep-dives")


@deep_dives_bp.route("", methods=["POST"])
@login_required
@daily_limit("research")
def create_deep_dive():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    cluster_id = data.get("cluster_id")
    podcast_id = data.get("podcast_id")
    title = (data.get("title") or "").strip()
    user_query = (data.get("query") or data.get("user_query") or "").strip()
    requested_format = data.get("format")  # article | podcast | both | auto/None
    requested_depth = data.get("depth")  # beginner | enthusiast | expert
    requested_duration = data.get("duration_minutes")
    voice = data.get("voice")
    run_sync = bool(data.get("sync", False))

    if not cluster_id and not title and not user_query:
        return jsonify({"error": "Provide a story cluster_id, title, or exploration query"}), 400

    session_obj = create_deep_dive_session(
        user_id=user.id,
        user_query=user_query,
        cluster_id=cluster_id,
        podcast_id=podcast_id,
        title=title,
        requested_format=requested_format,
        requested_depth=requested_depth,
        requested_duration=requested_duration,
        voice=voice,
        run_sync=run_sync,
    )
    return jsonify({"deep_dive": serialize_deep_dive(session_obj, include_details=True)}), 201


@deep_dives_bp.route("", methods=["GET"])
@login_required
def list_deep_dives():
    user = get_current_user()
    sessions = (
        DeepDiveSession.query.filter_by(user_id=user.id)
        .order_by(DeepDiveSession.updated_at.desc())
        .limit(40)
        .all()
    )
    return jsonify({"deep_dives": [serialize_deep_dive(s, include_details=False) for s in sessions]})


@deep_dives_bp.route("/<int:session_id>", methods=["GET"])
@login_required
def get_deep_dive(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404
    return jsonify({"deep_dive": serialize_deep_dive(session_obj, include_details=True)})


@deep_dives_bp.route("/<int:session_id>/article", methods=["POST"])
@login_required
@daily_limit("research")
def build_deep_dive_article(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404

    data = request.get_json(silent=True) or {}
    if data.get("depth") in {"beginner", "enthusiast", "expert"}:
        session_obj.depth_level = data["depth"]
        db.session.commit()

    generate_article_for_session(session_obj)
    return jsonify({"deep_dive": serialize_deep_dive(session_obj, include_details=True)})


@deep_dives_bp.route("/<int:session_id>/podcast", methods=["POST"])
@login_required
@daily_limit("episodes")
def build_deep_dive_podcast(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404

    data = request.get_json(silent=True) or {}
    duration = data.get("duration_minutes", 10)
    voice = data.get("voice")
    run_sync = bool(data.get("sync", False))
    try:
        duration = max(2, min(45, int(duration)))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid podcast duration"}), 400

    dd_pod = generate_podcast_for_session(session_obj, duration_minutes=duration, voice=voice, run_sync=run_sync)
    return jsonify(
        {
            "deep_dive": serialize_deep_dive(session_obj, include_details=True),
            "podcast_id": dd_pod.podcast_id,
        }
    ), 202


@deep_dives_bp.route("/<int:session_id>/both", methods=["POST"])
@login_required
@daily_limit("episodes")
def build_deep_dive_both(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404

    data = request.get_json(silent=True) or {}
    duration = int(data.get("duration_minutes", 10))
    voice = data.get("voice")
    run_sync = bool(data.get("sync", False))

    if not session_obj.articles:
        generate_article_for_session(session_obj)
    dd_pod = generate_podcast_for_session(session_obj, duration_minutes=duration, voice=voice, run_sync=run_sync)
    return jsonify(
        {
            "deep_dive": serialize_deep_dive(session_obj, include_details=True),
            "podcast_id": dd_pod.podcast_id,
        }
    ), 202


@deep_dives_bp.route("/<int:session_id>/ask", methods=["POST"])
@login_required
@daily_limit("cue")
def ask_followup(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404

    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Question is required"}), 400

    res = ask_deep_dive_followup(session_obj, question)
    return jsonify(res)


@deep_dives_bp.route("/<int:session_id>", methods=["DELETE"])
@login_required
def delete_deep_dive(session_id: int):
    user = get_current_user()
    session_obj = db.session.get(DeepDiveSession, session_id)
    if not session_obj or session_obj.user_id != user.id:
        return jsonify({"error": "Deep dive not found"}), 404

    # Chats about this deep dive keep their messages but lose the link (Postgres enforces it).
    AssistantConversation.query.filter_by(deep_dive_id=session_obj.id).update({"deep_dive_id": None})
    db.session.delete(session_obj)
    db.session.commit()
    return jsonify({"deleted": True, "id": session_id})

