from datetime import datetime, timedelta, timezone

from backend.extensions import db
from backend.models import Podcast, User


def test_daily_limit_blocks_after_the_cap(app, auth_client, monkeypatch):
    app.config["DAILY_LIMITS"] = {"cue": 2}
    monkeypatch.setattr(
        "backend.routes.assistant.interpret_cue_request",
        lambda *a, **k: {"action": "reply", "reply": "hi", "summary": "", "query": "hi"},
    )
    for _ in range(2):
        assert auth_client.post("/api/assistant/cue", json={"query": "hi"}).status_code == 200
    blocked = auth_client.post("/api/assistant/cue", json={"query": "hi"})
    assert blocked.status_code == 429
    body = blocked.get_json()
    assert body["limit_reached"] and "resets" in body["error"]

    usage = auth_client.get("/api/profile").get_json()["usage"]["cue"]
    assert usage == {"used": 2, "limit": 2}


def test_voice_previews_go_quiet_instead_of_erroring_at_the_cap(app, auth_client):
    import io

    app.config["DAILY_LIMITS"] = {"voice": 0}
    res = auth_client.post(
        "/api/assistant/transcribe",
        data={"partial": "1", "audio": (io.BytesIO(b"x" * 5000), "a.webm")},
        content_type="multipart/form-data",
    )
    assert res.status_code == 200 and res.get_json() == {"transcript": "", "partial": True}


def test_profile_shows_stats_and_name_can_change(app, auth_client):
    with app.app_context():
        user = User.query.filter_by(email="listener@newscast.test").first()
        db.session.add(Podcast(user_id=user.id, title="A", status="completed", actual_duration_seconds=300))
        db.session.commit()
    data = auth_client.get("/api/profile").get_json()
    assert data["stats"]["episodes"] == 1
    assert data["user"]["sign_in"] == "Email"
    assert set(data["usage"]) == {"episodes", "research", "cue", "voice"}

    assert auth_client.patch("/api/profile", json={"name": "  New   Name "}).get_json()["user"]["name"] == "New Name"
    assert auth_client.patch("/api/profile", json={"name": "   "}).status_code == 400


def test_stalled_episodes_are_marked_failed(app, auth_client):
    with app.app_context():
        user = User.query.filter_by(email="listener@newscast.test").first()
        old = Podcast(user_id=user.id, title="Stuck", status="processing")
        old.created_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        fresh = Podcast(user_id=user.id, title="Working", status="processing")
        db.session.add_all([old, fresh])
        db.session.commit()
        old_id, fresh_id = old.id, fresh.id

    assert auth_client.get(f"/api/podcasts/{old_id}").get_json()["podcast"]["status"] == "failed"
    active = auth_client.get("/api/podcasts/active").get_json()["podcast"]
    assert active["id"] == fresh_id
