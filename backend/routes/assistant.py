from flask import Blueprint, jsonify, request
from backend.auth import get_current_user, login_required
from backend.services.assistant_service import answer_contextual_question
from backend.services.voice_commands import parse_local_voice_command

assistant_bp = Blueprint("assistant", __name__, url_prefix="/api/assistant")


@assistant_bp.route("/ask", methods=["POST"])
@login_required
def ask():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Question is required"}), 400

    result = answer_contextual_question(
        user_id=user.id,
        question=question,
        podcast_id=data.get("podcast_id"),
        segment_id=data.get("segment_id"),
        current_time=data.get("current_time"),
        story_context=data.get("story_context"),
    )
    return jsonify(result)


@assistant_bp.route("/voice-command", methods=["POST"])
@login_required
def voice_command():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    transcript = (data.get("transcript") or "").strip()
    if not transcript:
        return jsonify({"error": "Voice transcript is required"}), 400

    parsed = parse_local_voice_command(transcript)
    if parsed["type"] in {"playback", "deep_dive"}:
        return jsonify({"command": parsed, "assistant": None})

    assistant_res = answer_contextual_question(
        user_id=user.id,
        question=transcript,
        podcast_id=data.get("podcast_id"),
        segment_id=data.get("segment_id"),
        current_time=data.get("current_time"),
        story_context=data.get("story_context"),
    )
    return jsonify({"command": parsed, "assistant": assistant_res})

