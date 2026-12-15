from datetime import date

from flask import Blueprint, jsonify, request
from backend.usage import daily_limit
from backend.auth import get_current_user, login_required
from backend.preferences import AVAILABLE_VOICES, get_or_create_preference, serialize_preferences
from backend.services.assistant_service import answer_contextual_question
from backend.services.cue_agent import answer_general_news_question, interpret_cue_request
from backend.services.llm_client import get_llm_client
from backend.services.voice_commands import parse_local_voice_command

MAX_AUDIO_BYTES = 8 * 1024 * 1024

assistant_bp = Blueprint("assistant", __name__, url_prefix="/api/assistant")


@assistant_bp.route("/ask", methods=["POST"])
@login_required
@daily_limit("cue")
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
@daily_limit("cue")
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


@assistant_bp.route("/cue", methods=["POST"])
@login_required
@daily_limit("cue")
def hey_cue():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    raw = (data.get("query") or data.get("transcript") or "").strip()
    if not raw:
        return jsonify({"error": "Say or type something for Cue"}), 400

    history = data.get("history") if isinstance(data.get("history"), list) else []
    result = interpret_cue_request(
        raw,
        AVAILABLE_VOICES,
        {
            "route": data.get("route"),
            "is_playing": data.get("is_playing"),
            "today": str(data.get("today") or date.today().strftime("%A, %B %d, %Y"))[:60],
            "history": history[-8:],
            "prefs": serialize_preferences(get_or_create_preference(user.id)),
        },
    )
    if result["action"] != "answer":
        return jsonify(result)

    if (data.get("podcast_id") or data.get("story_context")) and result.get("about_episode"):
        ans = answer_contextual_question(
            user_id=user.id,
            question=result["query"],
            podcast_id=data.get("podcast_id"),
            segment_id=data.get("segment_id"),
            current_time=data.get("current_time"),
            story_context=data.get("story_context"),
        )
    else:
        ans = answer_general_news_question(
            result["query"],
            search=result.get("search"),
            history=history[-8:],
            today=str(data.get("today") or date.today().strftime("%A, %B %d, %Y"))[:60],
            spoken=bool(data.get("spoken")),
        )
    return jsonify(
        {
            "action": "answer",
            "query": result["query"],
            "reply": ans.get("answer", ""),
            "story": ans.get("story_headline"),
            "sources": ans.get("sources", []),
            "offer": ans.get("offer"),
        }
    )


@assistant_bp.route("/transcribe", methods=["POST"])
@login_required
@daily_limit("voice")
def transcribe():
    audio = request.files.get("audio")
    if not audio:
        return jsonify({"error": "No audio received"}), 400
    blob = audio.read(MAX_AUDIO_BYTES + 1)
    if not blob:
        return jsonify({"error": "The recording was empty. Try again."}), 400
    if len(blob) > MAX_AUDIO_BYTES:
        return jsonify({"error": "Recording too long. Keep voice requests under a minute."}), 413

    client = get_llm_client()
    if not client.is_configured():
        return jsonify({"error": "Voice transcription needs an LLM API key on the server. Type your request instead."}), 503
    partial = request.form.get("partial") == "1"
    text = client.transcribe_audio(blob, audio.mimetype or "audio/webm", quick=partial)
    if partial:
        # Live preview while the user is still talking: best effort, never an error.
        return jsonify({"transcript": text or "", "partial": True})
    if text is None:
        return jsonify({"error": "Couldn't transcribe that. Try again or type your request."}), 502
    return jsonify({"transcript": text})

