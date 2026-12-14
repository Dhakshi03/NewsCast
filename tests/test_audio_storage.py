import os
from pathlib import Path

from backend.extensions import db
from backend.models import Podcast, PodcastAudio, User


def _episode_with_audio(app, data: bytes) -> int:
    with app.app_context():
        user = User.query.filter_by(email="listener@newscast.test").first()
        pod = Podcast(user_id=user.id, title="Test", status="completed", audio_filename="podcast_test.mp3")
        db.session.add(pod)
        db.session.flush()
        db.session.add(PodcastAudio(podcast_id=pod.id, data=data, size_bytes=len(data)))
        db.session.commit()
        return pod.id


def test_audio_restored_from_database_on_a_fresh_instance(app, auth_client):
    data = os.urandom(200_000)
    pid = _episode_with_audio(app, data)
    local = Path(app.config["AUDIO_CACHE_DIR"]) / "podcast_test.mp3"
    assert not local.exists()  # like a serverless instance that didn't generate it

    res = auth_client.get(f"/api/podcasts/{pid}/audio")
    assert res.status_code == 200
    assert res.data == data
    assert local.exists()  # cached locally for the next request


def test_long_audio_is_served_in_pieces_under_the_size_limit(app, auth_client):
    from backend.routes.podcasts import AUDIO_CHUNK_BYTES

    data = os.urandom(AUDIO_CHUNK_BYTES * 2 + 12345)
    pid = _episode_with_audio(app, data)

    got = b""
    start = 0
    while True:
        res = auth_client.get(f"/api/podcasts/{pid}/audio", headers={"Range": f"bytes={start}-"})
        assert res.status_code == 206
        assert len(res.data) <= AUDIO_CHUNK_BYTES
        got += res.data
        first, last_total = res.headers["Content-Range"].split(" ")[1].split("-")
        last, total = last_total.split("/")
        start = int(last) + 1
        if start >= int(total):
            break
    assert got == data

    tail = auth_client.get(f"/api/podcasts/{pid}/audio", headers={"Range": "bytes=-100"})
    assert tail.status_code == 206 and tail.data == data[-100:]
    assert auth_client.get(f"/api/podcasts/{pid}/audio", headers={"Range": f"bytes={len(data)}-"}).status_code == 416


def test_lost_audio_is_rebuilt_from_the_saved_script(app, auth_client, monkeypatch):
    from backend.models import PodcastSegment, TranscriptSentence

    def fake_tts(segments, voice, out_path, on_progress=None):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"ID3REBUILT" * 100)
        timed = [{**s, "segment_index": i, "start_time": i * 5.0, "end_time": i * 5.0 + 5} for i, s in enumerate(segments)]
        return {"segments": timed, "sentences": [], "total_duration_seconds": 5.0 * len(segments)}

    monkeypatch.setattr("backend.services.podcast_sync.synthesize_podcast_segments", fake_tts)
    with app.app_context():
        user = User.query.filter_by(email="listener@newscast.test").first()
        pod = Podcast(user_id=user.id, title="Old", status="completed", audio_filename="podcast_old.mp3")
        db.session.add(pod)
        db.session.flush()
        seg = PodcastSegment(podcast_id=pod.id, segment_index=0, headline="Intro", script_text="Hello there.")
        db.session.add(seg)
        db.session.flush()
        db.session.add(TranscriptSentence(podcast_id=pod.id, segment_id=seg.id, sentence_index=0, text="Hello there.", start_time=0, end_time=1))
        db.session.commit()
        pid = pod.id

    missing = auth_client.get(f"/api/podcasts/{pid}/audio")
    assert missing.status_code == 404 and missing.get_json()["rebuildable"]

    res = auth_client.post(f"/api/podcasts/{pid}/rebuild-audio")
    assert res.status_code == 200
    assert auth_client.get(f"/api/podcasts/{pid}/audio").data == b"ID3REBUILT" * 100
    with app.app_context():
        assert db.session.get(PodcastAudio, pid).size_bytes == 1000


def test_only_the_last_week_of_audio_is_kept(app, auth_client):
    from datetime import datetime, timedelta, timezone

    from backend.services.audio_store import trim_old_audio

    old_id = _episode_with_audio(app, b"old-audio")
    new_id = _episode_with_audio(app, b"new-audio")
    with app.app_context():
        db.session.get(PodcastAudio, old_id).created_at = datetime.now(timezone.utc) - timedelta(days=8)
        db.session.commit()
        assert trim_old_audio() == 1
        db.session.commit()
        assert db.session.get(PodcastAudio, old_id) is None
        assert db.session.get(PodcastAudio, new_id) is not None
        assert db.session.get(Podcast, old_id) is not None  # the episode itself stays
