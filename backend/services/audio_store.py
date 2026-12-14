"""Episode audio storage.

The MP3 is written to a local cache directory (fast) and also stored in the database
(durable, shared by every server instance). Reads use the local file when present and
otherwise restore it from the database.

Only the last AUDIO_KEEP_DAYS of audio are kept in the database. Older episodes keep their
title, script and transcript, and their audio is made again from the script if played.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from flask import current_app

from backend.extensions import db
from backend.models import Podcast, PodcastAudio

AUDIO_KEEP_DAYS = 7


def store_episode_audio(podcast: Podcast, path: Path) -> None:
    """Best effort: an episode still works on this instance even if the database copy fails."""
    try:
        data = Path(path).read_bytes()
        if not data:
            return
        # Savepoint: if this fails, only the audio copy is undone, not the episode's other changes.
        with db.session.begin_nested():
            row = db.session.get(PodcastAudio, podcast.id)
            if row is None:
                db.session.add(PodcastAudio(podcast_id=podcast.id, data=data, size_bytes=len(data)))
            else:
                row.data = data
                row.size_bytes = len(data)
                row.created_at = datetime.now(timezone.utc)  # restored audio counts as new
    except Exception as exc:  # noqa: BLE001
        print(f"[audio] could not store episode {podcast.id} audio in the database: {type(exc).__name__}")
        return
    trim_old_audio()


def trim_old_audio(keep_days: int = AUDIO_KEEP_DAYS) -> int:
    """Free database space: drop stored audio older than keep_days. Episodes themselves stay."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
        with db.session.begin_nested():
            removed = PodcastAudio.query.filter(PodcastAudio.created_at < cutoff).delete(synchronize_session=False)
        if removed:
            print(f"[audio] freed audio of {removed} episode(s) older than {keep_days} days")
        return removed
    except Exception as exc:  # noqa: BLE001
        print(f"[audio] could not trim old audio: {type(exc).__name__}")
        return 0


def episode_audio_path(podcast: Podcast) -> Optional[Path]:
    """Local path of the episode's MP3, restoring it from the database if this instance lacks it."""
    if not podcast.audio_filename:
        return None
    path = Path(current_app.config["AUDIO_CACHE_DIR"]) / podcast.audio_filename
    if path.exists() and path.stat().st_size > 0:
        return path
    row = db.session.get(PodcastAudio, podcast.id)
    if row is None or not row.data:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(row.data)
    tmp.replace(path)
    return path
