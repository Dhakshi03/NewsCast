from pathlib import Path
from flask import Blueprint, current_app, jsonify, request, send_file
from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import ListeningHistory, Podcast
from backend.preferences import AVAILABLE_VOICES
from backend.services.podcast_sync import serialize_podcast, start_daily_podcast_job
from backend.services.tts_service import synthesize_preview_clip

podcasts_bp = Blueprint("podcasts", __name__, url_prefix="/api")


@podcasts_bp.route("/voices", methods=["GET"])
def list_voices():
    return jsonify({"voices": AVAILABLE_VOICES})


@podcasts_bp.route("/voices/preview", methods=["GET"])
@login_required
def preview_voice():
    voice_id = (request.args.get("voice") or "en-US-AndrewNeural").strip()
    valid_ids = {v["id"]: v for v in AVAILABLE_VOICES}
    if voice_id not in valid_ids:
        return jsonify({"error": "Unknown voice id"}), 400

    voice_meta = valid_ids[voice_id]
    cache_path = Path(current_app.config["AUDIO_CACHE_DIR"]) / "previews" / f"{voice_id}.mp3"
    if not cache_path.exists():
        sample_text = (
            f"Hello, I'm {voice_meta['name']}. "
            "Welcome to Newscast, your personalised daily news briefing and deep dive companion."
        )
        try:
            synthesize_preview_clip(sample_text, voice_id, cache_path)
        except Exception as exc:
            return jsonify({"error": f"Voice preview unavailable: {exc}"}), 503

    return send_file(cache_path, mimetype="audio/mpeg", as_attachment=False)


@podcasts_bp.route("/podcasts/generate", methods=["POST"])
@login_required
def generate_podcast():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    duration = data.get("duration_minutes")
    voice = data.get("voice")
    topics = data.get("topics")
    force = bool(data.get("force", False))
    cluster_ids = data.get("cluster_ids")
    run_sync = bool(data.get("sync", False))
    focus = str(data.get("focus") or "").strip()[:160] or None

    if topics is not None:
        if not isinstance(topics, list):
            return jsonify({"error": "topics must be a list"}), 400
        topics = [str(t).strip() for t in topics if str(t).strip()]
        if not topics:
            return jsonify({"error": "Select at least one topic"}), 400

    if duration is not None:
        try:
            duration = int(duration)
            if duration < 1 or duration > 45:
                return jsonify({"error": "Duration must be between 1 and 45 minutes"}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid duration"}), 400

    podcast, reused = start_daily_podcast_job(
        user.id,
        duration_minutes=duration,
        voice=voice,
        topics=topics,
        force=force,
        cluster_ids=cluster_ids,
        run_sync=run_sync,
        focus=focus,
    )
    return jsonify({"podcast": serialize_podcast(podcast, include_details=(podcast.status == "completed")), "reused": reused}), 202 if podcast.status in {"pending", "processing"} else 200


@podcasts_bp.route("/podcasts", methods=["GET"])
@login_required
def list_podcasts():
    user = get_current_user()
    podcasts = (
        Podcast.query.filter_by(user_id=user.id)
        .order_by(Podcast.created_at.desc())
        .limit(40)
        .all()
    )
    history_rows = ListeningHistory.query.filter_by(user_id=user.id).all()
    history_map = {h.podcast_id: h for h in history_rows}

    items = []
    for p in podcasts:
        d = serialize_podcast(p, include_details=False)
        h = history_map.get(p.id)
        d["listening_history"] = (
            {
                "position_seconds": h.position_seconds,
                "playback_speed": h.playback_speed,
                "completed": h.completed,
                "last_played_at": h.last_played_at.isoformat() if h.last_played_at else None,
            }
            if h
            else None
        )
        items.append(d)

    return jsonify({"podcasts": items})


@podcasts_bp.route("/podcasts/<int:podcast_id>", methods=["GET"])
@login_required
def get_podcast(podcast_id: int):
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404
    return jsonify({"podcast": serialize_podcast(podcast, include_details=True)})


@podcasts_bp.route("/podcasts/<int:podcast_id>/segments", methods=["GET"])
@login_required
def get_podcast_segments(podcast_id: int):
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404
    data = serialize_podcast(podcast, include_details=True)
    return jsonify({"podcast_id": podcast.id, "segments": data["segments"]})


@podcasts_bp.route("/podcasts/<int:podcast_id>/transcript", methods=["GET"])
@login_required
def get_podcast_transcript(podcast_id: int):
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404
    data = serialize_podcast(podcast, include_details=True)
    return jsonify(
        {
            "podcast_id": podcast.id,
            "script_text": data.get("script_text", ""),
            "sentences": data.get("sentences", []),
        }
    )


@podcasts_bp.route("/podcasts/<int:podcast_id>/audio", methods=["GET"])
@login_required
def get_podcast_audio(podcast_id: int):
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404
    if not podcast.audio_filename:
        return jsonify({"error": "Audio not generated yet"}), 404

    audio_path = Path(current_app.config["AUDIO_CACHE_DIR"]) / podcast.audio_filename
    if not audio_path.exists():
        return jsonify({"error": "Server cache file missing; check your local device library"}), 404

    as_download = request.args.get("download") == "1"
    return send_file(
        audio_path,
        mimetype="audio/mpeg",
        as_attachment=as_download,
        download_name=f"newscast-episode-{podcast.id}.mp3",
        conditional=True,
    )


@podcasts_bp.route("/podcasts/<int:podcast_id>/history", methods=["POST"])
@login_required
def update_listening_history(podcast_id: int):
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404

    data = request.get_json(silent=True) or {}
    row = ListeningHistory.query.filter_by(user_id=user.id, podcast_id=podcast.id).first()
    if not row:
        row = ListeningHistory(user_id=user.id, podcast_id=podcast.id)
        db.session.add(row)

    if "position_seconds" in data:
        row.position_seconds = max(0.0, float(data["position_seconds"]))
    if "playback_speed" in data:
        row.playback_speed = max(0.5, min(2.0, float(data["playback_speed"])))
    if "completed" in data:
        row.completed = bool(data["completed"])

    db.session.commit()
    return jsonify({"status": "saved", "position_seconds": row.position_seconds})

