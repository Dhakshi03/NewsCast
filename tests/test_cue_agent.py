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


def test_keyword_backup_understands_spoken_requests(monkeypatch):
    res = _ask("generate a three minute sports briefing", monkeypatch)
    assert res["action"] == "generate_podcast"
    assert res["params"]["duration_minutes"] == 3
    assert res["params"]["topics"] == ["Sports"]


def test_gemini_busy_retries_on_other_model(monkeypatch):
    from backend.services import llm_client as lc

    calls = []

    class Resp:
        def __init__(self, code):
            self.status_code = code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(self.status_code)

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}

    def fake_post(url, json=None, timeout=None):
        calls.append(url.split("/models/")[1].split(":")[0])
        return Resp(503 if len(calls) == 1 else 200)

    monkeypatch.setattr(lc.requests, "post", fake_post)
    monkeypatch.setattr(lc.time, "sleep", lambda s: None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", lc.GEMINI_FALLBACK_MODEL)
    assert lc.LLMClient().generate_json("s", "u") == {"ok": True}
    assert calls == [lc.GEMINI_FALLBACK_MODEL, lc.GEMINI_ALT_MODEL]


def test_specific_story_becomes_a_focused_episode(monkeypatch):
    res = _ask("make a podcast about the passport details of politicians being exposed", monkeypatch)
    assert res["action"] == "generate_podcast"
    assert res["params"]["focus"] == "the passport details of politicians being exposed"
    assert res["params"]["topics"] is None


def test_focus_keywords_drop_filler_words():
    from backend.services.news_collector import focus_keywords

    assert focus_keywords("the passport details of politicians being exposed") == ["passport", "details", "politicians", "exposed"]
