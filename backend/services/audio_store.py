"""Episode audio storage.

The MP3 is written to a local cache directory (fast) and also stored in the database
(durable, shared by every server instance). Reads use the local file when present and
otherwise restore it from the database.
"""

from pathlib import Path
from typing import Optional

from flask import current_app

from backend.extensions import db
from backend.models import Podcast, PodcastAudio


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
    except Exception as exc:  # noqa: BLE001
        print(f"[audio] could not store episode {podcast.id} audio in the database: {type(exc).__name__}")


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
