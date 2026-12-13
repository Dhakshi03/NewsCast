from backend.preferences import AVAILABLE_VOICES
from backend.services.cue_agent import interpret_cue_request, strip_wake_phrase


def _ask(text, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    return interpret_cue_request(text, AVAILABLE_VOICES)


def test_strip_wake_phrase():
    assert strip_wake_phrase("Hey Cue, open the news") == "open the news"
    assert strip_wake_phrase("ok cue what's up") == "what's up"
    assert strip_wake_phrase("quantum news") == "quantum news"


def test_generate_with_defaults(monkeypatch):
    res = _ask("Hey Cue, generate my today's podcast with all the defaults", monkeypatch)
    assert res["action"] == "generate_podcast"
    assert res["params"] == {"topics": None, "duration_minutes": None, "voice": None, "force": False}


def test_generate_with_overrides(monkeypatch):
    res = _ask("Cue, make a 10 minute podcast on AI and cricket using Aria", monkeypatch)
    assert res["action"] == "generate_podcast"
    assert res["params"]["duration_minutes"] == 10
    assert res["params"]["topics"] == ["Artificial Intelligence", "Sports"]
    assert res["params"]["voice"] == "en-US-AriaNeural"


def test_navigation_and_playback(monkeypatch):
    assert _ask("open the news", monkeypatch)["route"] == "discover"
    assert _ask("take me to my library", monkeypatch)["route"] == "my-podcasts"
    assert _ask("play at 1.5x", monkeypatch)["command"]["value"] == 1.5
    assert _ask("play my latest briefing", monkeypatch)["action"] == "play_latest"


def test_questions_fall_through_to_answer(monkeypatch):
    res = _ask("what's happening with interest rates?", monkeypatch)
    assert res["action"] == "answer"
    assert res["query"] == "what's happening with interest rates?"


def test_cue_endpoint_requires_auth(client):
    resp = client.post("/api/assistant/cue", json={"query": "open news"})
    assert resp.status_code == 401


def test_past_date_podcast_is_not_silently_generated(monkeypatch):
    res = _ask("is it possible for you to generate Dec 1, 2026's podcast", monkeypatch)
    assert res["action"] == "reply"
    assert "date" in res["reply"]


def test_questions_are_not_treated_as_playback(monkeypatch):
    res = _ask("why did the market pause trading today?", monkeypatch)
    assert res["action"] == "answer"
