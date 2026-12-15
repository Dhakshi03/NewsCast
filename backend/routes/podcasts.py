import re
from pathlib import Path
from flask import Blueprint, Response, current_app, jsonify, request, send_file
from backend.usage import daily_limit
from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import ListeningHistory, Podcast
from backend.preferences import AVAILABLE_VOICES
from backend.services.audio_store import episode_audio_path
from backend.services.podcast_sync import expire_stalled_jobs, rebuild_episode_audio, refresh_episode_names, serialize_podcast, start_daily_podcast_job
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
@daily_limit("episodes")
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
    if expire_stalled_jobs(user.id):
        podcasts = Podcast.query.filter_by(user_id=user.id).order_by(Podcast.created_at.desc()).limit(40).all()
    try:
        refresh_episode_names(podcasts)
    except Exception as exc:  # noqa: BLE001 - names are cosmetic; never break the list
        db.session.rollback()
        print(f"[names] could not rename older episodes: {type(exc).__name__}")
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
    if podcast.status in ("pending", "processing") and expire_stalled_jobs(user.id):
        db.session.refresh(podcast)
    return jsonify({"podcast": serialize_podcast(podcast, include_details=True)})


@podcasts_bp.route("/podcasts/active", methods=["GET"])
@login_required
def get_active_podcast():
    """The episode being made right now, so the app can show live progress while it waits."""
    user = get_current_user()
    expire_stalled_jobs(user.id)
    podcast = (
        Podcast.query.filter_by(user_id=user.id)
        .filter(Podcast.status.in_(["pending", "processing"]))
        .order_by(Podcast.created_at.desc())
        .first()
    )
    return jsonify({"podcast": serialize_podcast(podcast) if podcast else None})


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

    audio_path = episode_audio_path(podcast)
    if audio_path is None:
        return jsonify({"error": "Episode audio is missing", "rebuildable": True}), 404
    return _send_audio_range(audio_path, podcast.id, as_download=request.args.get("download") == "1")


@podcasts_bp.route("/podcasts/<int:podcast_id>/rebuild-audio", methods=["POST"])
@login_required
def rebuild_podcast_audio(podcast_id: int):
    """Make the narration again from the saved script (for episodes whose audio was lost)."""
    user = get_current_user()
    podcast = db.session.get(Podcast, podcast_id)
    if not podcast or podcast.user_id != user.id:
        return jsonify({"error": "Podcast not found"}), 404
    if episode_audio_path(podcast) is None:
        try:
            ok = rebuild_episode_audio(podcast)
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            print(f"[audio] rebuild of episode {podcast.id} failed: {type(exc).__name__}: {exc}")
            return jsonify({"error": "Couldn't restore this episode's audio. Try again in a moment."}), 502
        if not ok:
            return jsonify({"error": "This episode has no saved script to restore from."}), 410
    return jsonify({"podcast": serialize_podcast(podcast, include_details=True)})


# Vercel rejects function responses over 4.5 MB, so audio goes out in pieces of at most this size.
# Media players request byte ranges anyway and simply ask for the next piece.
AUDIO_CHUNK_BYTES = 3 * 1024 * 1024


def _send_audio_range(path: Path, podcast_id: int, as_download: bool = False):
    size = path.stat().st_size
    start, end = 0, size - 1
    rng = request.headers.get("Range", "")
    m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
        else:  # suffix range: last N bytes
            start = max(0, size - int(m.group(2)))
        if start >= size:
            return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
    end = min(end, size - 1, start + AUDIO_CHUNK_BYTES - 1)
    partial = bool(m) or (end - start + 1) < size
    with open(path, "rb") as fh:
        fh.seek(start)
        data = fh.read(end - start + 1)
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(len(data)),
        "Cache-Control": "private, max-age=86400",
    }
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if as_download:
        headers["Content-Disposition"] = f'attachment; filename="newscast-episode-{podcast_id}.mp3"'
    return Response(data, status=206 if partial else 200, mimetype="audio/mpeg", headers=headers)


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

