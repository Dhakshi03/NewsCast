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
