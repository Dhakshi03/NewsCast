from datetime import datetime, timezone
from pathlib import Path
from backend.extensions import db
from backend.models import ClusterArticle, NewsArticle, StoryCluster
from backend.services.deep_dive_service import infer_format_and_depth
from backend.services.voice_commands import parse_local_voice_command


def test_voice_command_local_parsing():
    assert parse_local_voice_command("Pause")["action"] == "pause"
    assert parse_local_voice_command("Resume")["action"] == "resume"
    assert parse_local_voice_command("Skip this story")["action"] == "next_story"
    assert parse_local_voice_command("Repeat that")["action"] == "repeat_story"
    assert parse_local_voice_command("Go back 15 seconds")["action"] == "rewind_15"
    speed_cmd = parse_local_voice_command("Play at 1.5x")
    assert speed_cmd["type"] == "playback"
    assert speed_cmd["action"] == "set_speed"
    assert speed_cmd["value"] == 1.5

    q_cmd = parse_local_voice_command("Why is this important?")
    assert q_cmd["type"] == "question"


def test_format_and_depth_inference():
    r1 = infer_format_and_depth("Give me a detailed technical breakdown that I can read.")
    assert r1["recommended_format"] == "article"

    r2 = infer_format_and_depth("Explain this entire development to me in a 10-minute podcast.")
    assert r2["recommended_format"] == "podcast"
    assert r2["duration_minutes"] == 10

    r3 = infer_format_and_depth("Explain it for a beginner", requested_format="both")
    assert r3["recommended_format"] == "both"
    assert r3["depth_level"] == "beginner"


def test_deep_dive_lifecycle_and_assistant(app, auth_client, monkeypatch):
    with app.app_context():
        now = datetime.now(timezone.utc)
        art = NewsArticle(
            headline="Healthcare Network Investigates Ransomware Disruption Across Regional Clinics",
            description="Officials confirmed a ransomware incident disrupted scheduling systems while patient care continued on backup protocols.",
            source="BleepingComputer",
            original_url="https://example.com/ransomware-1",
            publication_date=now,
            category="Cybersecurity",
            content="Detailed technical reporting noted initial access via an unpatched VPN appliance.",
        )
        db.session.add(art)
        db.session.flush()
        cluster = StoryCluster(
            title=art.headline,
            summary=art.description,
            category="Cybersecurity",
            primary_source="BleepingComputer",
            published_at=now,
        )
        db.session.add(cluster)
        db.session.flush()
        db.session.add(ClusterArticle(cluster_id=cluster.id, article_id=art.id, similarity_score=1.0))
        db.session.commit()
        cid = cluster.id

    monkeypatch.setattr("backend.services.deep_dive_service.search_live_sources_for_query", lambda *a, **kw: [])
    monkeypatch.setattr("backend.services.deep_dive_service.fetch_article_body", lambda *a, **kw: "")

    def fake_tts(segments, voice, output_path: Path):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"ID3DDAUDIO" * 30)
        return {
            "audio_path": str(output_path),
            "total_duration_seconds": 18.0,
            "segments": [{**s, "segment_index": i, "start_time": i * 3.0, "end_time": (i + 1) * 3.0} for i, s in enumerate(segments)],
            "sentences": [{"segment_index": 0, "text": "Intro.", "start_time": 0.0, "end_time": 3.0, "word_timings": []}],
        }

    monkeypatch.setattr("backend.services.deep_dive_service.synthesize_podcast_segments", fake_tts)

    # Create article deep dive
    dd_res = auth_client.post(
        "/api/deep-dives",
        json={
            "cluster_id": cid,
            "query": "Give me a detailed technical breakdown that I can read.",
            "depth": "enthusiast",
        },
    )
    assert dd_res.status_code == 201
    dd = dd_res.get_json()["deep_dive"]
    assert dd["has_article"] is True
    assert "## Detailed Explanation" in dd["articles"][0]["content_markdown"]
    assert "## Original Source References" in dd["articles"][0]["content_markdown"]

    # Follow-up question
    q_res = auth_client.post(f"/api/deep-dives/{dd['id']}/ask", json={"question": "Can you explain the attack methodology?"})
    assert q_res.status_code == 200
    assert "answer" in q_res.get_json()

    # Convert same research session into a 10-minute podcast
    p_res = auth_client.post(f"/api/deep-dives/{dd['id']}/podcast", json={"duration_minutes": 10, "sync": True})
    assert p_res.status_code == 202
    assert p_res.get_json()["deep_dive"]["has_podcast"] is True

    # Assistant voice command & contextual ask
    vc = auth_client.post("/api/assistant/voice-command", json={"transcript": "Play at 1.5x"})
    assert vc.status_code == 200
    assert vc.get_json()["command"]["action"] == "set_speed"

    ask = auth_client.post(
        "/api/assistant/ask",
        json={
            "question": "Why is this important?",
            "story_context": {"headline": "Healthcare Ransomware", "short_summary": "Disrupted scheduling.", "source": "BleepingComputer"},
        },
    )
    assert ask.status_code == 200
    assert "answer" in ask.get_json()

    # Delete deep dive
    del_res = auth_client.delete(f"/api/deep-dives/{dd['id']}")
    assert del_res.status_code == 200
    assert auth_client.get(f"/api/deep-dives/{dd['id']}").status_code == 404

