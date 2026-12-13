from datetime import datetime, timezone
from pathlib import Path
from backend.extensions import db
from backend.models import NewsArticle, StoryCluster
from backend.services.tts_service import synthesize_podcast_segments


def test_podcast_generation_with_mocked_tts(app, auth_client, monkeypatch):
    with app.app_context():
        now = datetime.now(timezone.utc)
        art = NewsArticle(
            headline="New Semiconductor Fab Milestone Announced for Next-Gen AI Accelerators",
            description="Chipmakers confirmed pilot production of 2nm wafers aimed at energy-efficient AI data centers.",
            source="Ars Technica",
            original_url="https://example.com/chip-1",
            publication_date=now,
            category="Technology",
            geo_tag="Worldwide",
        )
        db.session.add(art)
        db.session.commit()

    def fake_tts(segments, voice, output_path: Path, on_progress=None):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"ID3FAKEAUDIOBYTES" * 40)
        cursor = 0.0
        timed_segs = []
        timed_sents = []
        for idx, s in enumerate(segments):
            dur = 6.0
            timed_segs.append({**s, "segment_index": idx, "start_time": cursor, "end_time": cursor + dur})
            timed_sents.append(
                {
                    "segment_index": idx,
                    "text": s["script_text"].split(".")[0] + ".",
                    "start_time": cursor,
                    "end_time": cursor + dur,
                    "word_timings": [],
                }
            )
            cursor += dur
        return {
            "audio_path": str(output_path),
            "total_duration_seconds": cursor,
            "segments": timed_segs,
            "sentences": timed_sents,
        }

    monkeypatch.setattr("backend.services.podcast_sync.synthesize_podcast_segments", fake_tts)
    monkeypatch.setattr("backend.services.podcast_sync.collect_news_for_preferences", lambda *a, **kw: NewsArticle.query.all())

    res = auth_client.post("/api/podcasts/generate", json={"duration_minutes": 5, "sync": True})
    assert res.status_code == 200
    pod = res.get_json()["podcast"]
    assert pod["status"] == "completed"
    assert pod["actual_duration_seconds"] > 0
    assert len(pod["segments"]) >= 3
    assert len(pod["sentences"]) >= 3

    # Verify duplicate fingerprint reuse works when called again immediately
    res2 = auth_client.post("/api/podcasts/generate", json={"duration_minutes": 5, "sync": True})
    assert res2.get_json()["reused"] is True
    assert res2.get_json()["podcast"]["id"] == pod["id"]

    # Audio, segments, transcript endpoints
    pid = pod["id"]
    assert auth_client.get(f"/api/podcasts/{pid}/segments").status_code == 200
    assert auth_client.get(f"/api/podcasts/{pid}/transcript").status_code == 200
    audio_resp = auth_client.get(f"/api/podcasts/{pid}/audio")
    assert audio_resp.status_code == 200
    assert audio_resp.data.startswith(b"ID3")
    audio_resp.close()

    # Override topics, duration, and voice for a single episode without overwriting saved defaults
    pref_before = auth_client.get("/api/preferences").get_json()["preferences"]
    custom_res = auth_client.post(
        "/api/podcasts/generate",
        json={
            "topics": ["Science"],
            "duration_minutes": 8,
            "voice": "en-GB-SoniaNeural",
            "sync": True,
        },
    )
    assert custom_res.status_code == 200
    custom_pod = custom_res.get_json()["podcast"]
    assert custom_res.get_json()["reused"] is False
    assert custom_pod["requested_duration_minutes"] == 8
    assert custom_pod["voice"] == "en-GB-SoniaNeural"

    pref_after = auth_client.get("/api/preferences").get_json()["preferences"]
    assert pref_after["topics"] == pref_before["topics"]
    assert pref_after["podcast_duration_minutes"] == pref_before["podcast_duration_minutes"]
    assert pref_after["preferred_voice"] == pref_before["preferred_voice"]


def test_user_isolation_on_podcasts(app, client):
    # User 1
    c1 = app.test_client()
    c1.post("/api/auth/register", json={"name": "U1", "email": "u1@test.com", "password": "password123"})
    with app.app_context():
        from backend.models import Podcast, User
        u1 = User.query.filter_by(email="u1@test.com").first()
        p = Podcast(user_id=u1.id, title="Private Ep", status="completed")
        db.session.add(p)
        db.session.commit()
        pid = p.id

    # User 2 cannot access User 1's podcast
    c2 = app.test_client()
    c2.post("/api/auth/register", json={"name": "U2", "email": "u2@test.com", "password": "password123"})
    assert c2.get(f"/api/podcasts/{pid}").status_code == 404
    assert c2.get(f"/api/podcasts/{pid}/audio").status_code == 404



def test_generated_episode_audio_is_saved_to_the_database(app, auth_client, monkeypatch):
    from backend.models import PodcastAudio

    test_podcast_generation_with_mocked_tts(app, auth_client, monkeypatch)
    with app.app_context():
        rows = PodcastAudio.query.all()
        assert rows and rows[0].size_bytes > 0
