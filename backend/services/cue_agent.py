"""Cue — the app-wide voice/text agent ("Hey Cue").

Turns a free-form request into one structured action the frontend can execute:
  generate_podcast | navigate | playback | play_latest | deep_dive | answer

A deterministic parser handles the common requests instantly; when an LLM is
configured it is used for anything the parser is unsure about.
"""

import re
from typing import Optional

from backend.services.llm_client import get_llm_client
from backend.services.voice_commands import parse_local_voice_command

WAKE_RE = re.compile(r"^\s*(?:hey|hi|ok|okay|yo)?[\s,]*(?:cue|queue|q|kyu)\b[\s,.:!?-]*", re.IGNORECASE)

ROUTES = {
    "dashboard": "Today's Briefing",
    "discover": "News",
    "my-podcasts": "your Library",
    "my-deep-dives": "your Deep Dives",
    "settings": "Settings",
    "generate": "the briefing builder",
    "player": "the player",
    "deep-dive": "Deep Dive Studio",
}

TOPIC_ALIASES = {
    "ai": "Artificial Intelligence",
    "a.i.": "Artificial Intelligence",
    "artificial intelligence": "Artificial Intelligence",
    "tech": "Technology",
    "technology": "Technology",
    "cyber": "Cybersecurity",
    "cybersecurity": "Cybersecurity",
    "cyber security": "Cybersecurity",
    "security": "Cybersecurity",
    "science": "Science",
    "business": "Business and Finance",
    "finance": "Business and Finance",
    "markets": "Business and Finance",
    "economy": "Business and Finance",
    "politics": "Politics",
    "world": "World Affairs",
    "world news": "World Affairs",
    "world affairs": "World Affairs",
    "global": "World Affairs",
    "international": "World Affairs",
    "india": "India News",
    "india news": "India News",
    "sport": "Sports",
    "sports": "Sports",
    "cricket": "Sports",
    "football": "Sports",
    "entertainment": "Entertainment",
    "movies": "Entertainment",
    "health": "Health",
    "environment": "Environment",
    "climate": "Environment",
    "startups": "Startups",
    "startup": "Startups",
}


def strip_wake_phrase(text: str) -> str:
    cleaned = WAKE_RE.sub("", text or "", count=1).strip()
    return cleaned or (text or "").strip()


def _normalize_topic(raw: str) -> Optional[str]:
    t = re.sub(r"\s+", " ", (raw or "").strip(" .,!?").lower())
    t = re.sub(r"^(?:the|latest|today'?s?)\s+", "", t)
    t = re.sub(r"\s+(?:news|stories|updates|headlines)$", "", t) if t not in {"india news", "world news"} else t
    if not t or t in {"default", "defaults", "my defaults", "usual", "my usual", "my topics", "all the defaults"}:
        return None
    return TOPIC_ALIASES.get(t) or " ".join(w.capitalize() for w in t.split())


def _match_voice(text: str, voices: list[dict]) -> Optional[str]:
    low = text.lower()
    for v in voices:
        name = (v.get("name") or "").lower()
        if name and re.search(rf"\b{re.escape(name)}\b", low):
            return v["id"]
    return None


def _parse_generate(low: str, voices: list[dict]) -> Optional[dict]:
    wants_generate = re.search(r"\b(generate|create|make|build|prepare|produce|cook up|whip up)\b", low)
    about_podcast = re.search(r"\b(podcast|briefing|episode|bulletin|news ?cast|rundown)\b", low)
    if not (wants_generate and about_podcast):
        return None

    duration = None
    dur = re.search(r"(\d+)\s*[- ]?\s*(?:min|minute)", low)
    if dur:
        duration = max(1, min(45, int(dur.group(1))))

    topics = None
    if "default" not in low:
        m = re.search(
            r"\b(?:on|about|covering|for topics?|topics?|focused on)\s+(.+?)"
            r"(?:\s+(?:for|in|with|using|that|which|lasting)\b.*|\s*[.?!]?$)",
            low,
        )
        if m:
            parts = [_normalize_topic(p) for p in re.split(r",|\band\b|&|\bplus\b", m.group(1))]
            parts = [p for p in parts if p]
            if parts:
                topics = list(dict.fromkeys(parts))

    voice = _match_voice(low, voices)
    force = bool(re.search(r"\b(fresh|new one|another|again|regenerate)\b", low))

    if not (duration or topics or voice):
        reply = "On it! Making today's briefing with your usual settings."
    else:
        reply = "On it! Making a " + (f"{duration}-minute " if duration else "") + "briefing"
        if topics:
            reply += " on " + (", ".join(topics[:-1]) + " and " + topics[-1] if len(topics) > 1 else topics[0])
        if voice:
            reply += ", read by " + next((v["name"] for v in voices if v["id"] == voice), "your chosen voice")
        reply += "."
    return {
        "action": "generate_podcast",
        "params": {"topics": topics, "duration_minutes": duration, "voice": voice, "force": force},
        "reply": reply,
    }


def _parse_navigation(low: str) -> Optional[dict]:
    nav_verb = r"(?:open|go to|goto|show|show me|take me to|navigate to|switch to|bring up|launch)"
    targets = [
        (r"(?:general |the |all )?news(?: feed| page)?|discover|headlines", "discover"),
        (r"(?:my )?library|(?:my |saved )?podcasts|(?:my )?episodes", "my-podcasts"),
        (r"(?:my )?deep ?dives", "my-deep-dives"),
        (r"settings|preferences|profile|account", "settings"),
        (r"home|dashboard|today'?s? briefing|today", "dashboard"),
        (r"player|now playing", "player"),
        (r"deep ?dive studio", "deep-dive"),
    ]
    for pattern, route in targets:
        if re.search(rf"\b{nav_verb}\s+(?:the\s+|my\s+)?(?:{pattern})\b", low) or re.fullmatch(rf"(?:{pattern})", low):
            return {"action": "navigate", "route": route, "reply": f"Opening {ROUTES[route]}."}
    return None


def _parse_deterministic(text: str, voices: list[dict]) -> Optional[dict]:
    low = re.sub(r"\s+", " ", text.lower()).strip()

    gen = _parse_generate(low, voices)
    if gen:
        return gen

    if re.search(r"\b(play|listen to|resume)\b.*\b(latest|last|today'?s?|recent|my)\b.*\b(podcast|briefing|episode)\b", low):
        return {"action": "play_latest", "reply": "Playing your latest briefing."}

    deep = re.search(r"\bdeep ?dive\s+(?:on|into|about)\s+(.+)$", low)
    if deep:
        topic = deep.group(1).strip(" .?!")
        return {"action": "deep_dive", "topic": topic, "reply": f"Setting up a deep dive on {topic}."}

    nav = _parse_navigation(low)
    if nav:
        return nav

    parsed = parse_local_voice_command(text)
    if parsed["type"] == "playback":
        labels = {
            "pause": "Paused.",
            "resume": "Resuming.",
            "next_story": "Skipping to the next story.",
            "prev_story": "Going back a story.",
            "repeat_story": "Repeating this story.",
            "rewind_15": "Rewinding 15 seconds.",
            "forward_15": "Jumping ahead 15 seconds.",
            "set_speed": f"Speed set to {parsed.get('value')}x.",
        }
        return {"action": "playback", "command": parsed, "reply": labels.get(parsed["action"], "Okay.")}
    return None


def _parse_with_llm(text: str, voices: list[dict], context: dict) -> Optional[dict]:
    client = get_llm_client()
    if not client.is_configured():
        return None
    voice_list = ", ".join(f"{v['name']} ({v['id']})" for v in voices)
    system = (
        "You are Cue, the voice assistant inside Newscast, a personalised AI news-podcast app. "
        "Classify the user's request into exactly one action and return JSON with keys: "
        '"action" (one of generate_podcast, navigate, playback, play_latest, deep_dive, answer), '
        '"topics" (list of short topic names or null), "duration_minutes" (int 1-45 or null), '
        '"voice" (voice id or null), "route" (one of dashboard, discover, my-podcasts, my-deep-dives, settings, player or null), '
        '"playback_action" (pause, resume, next_story, prev_story, repeat_story, rewind_15, forward_15, set_speed or null), '
        '"speed" (number or null), "topic" (string for deep_dive or null), "reply" (one short friendly sentence confirming what you will do). '
        "Use generate_podcast when they want a new briefing/podcast/episode made; leave topics/duration/voice null to keep their defaults. "
        "Use answer for any question about news or anything else. "
        f"Available voices: {voice_list}."
    )
    user = f"User request: {text}\nCurrent page: {context.get('route') or 'unknown'}\nIs a podcast playing: {bool(context.get('is_playing'))}"
    data = client.generate_json(system, user, temperature=0.1, max_tokens=400)
    if not isinstance(data, dict):
        return None

    action = data.get("action")
    reply = (data.get("reply") or "").strip()
    if action == "generate_podcast":
        topics = data.get("topics")
        if isinstance(topics, list):
            topics = [t for t in (_normalize_topic(str(x)) for x in topics) if t] or None
        else:
            topics = None
        dur = data.get("duration_minutes")
        try:
            dur = max(1, min(45, int(dur))) if dur else None
        except (TypeError, ValueError):
            dur = None
        voice = data.get("voice") if any(v["id"] == data.get("voice") for v in voices) else None
        return {
            "action": "generate_podcast",
            "params": {"topics": topics, "duration_minutes": dur, "voice": voice, "force": False},
            "reply": reply or "Generating your briefing.",
        }
    if action == "navigate" and data.get("route") in ROUTES:
        return {"action": "navigate", "route": data["route"], "reply": reply or f"Opening {ROUTES[data['route']]}."}
    if action == "playback" and data.get("playback_action"):
        cmd = {"type": "playback", "action": data["playback_action"]}
        if data["playback_action"] == "set_speed":
            try:
                cmd["value"] = float(data.get("speed") or 1.0)
            except (TypeError, ValueError):
                cmd["value"] = 1.0
        return {"action": "playback", "command": cmd, "reply": reply or "Okay."}
    if action == "play_latest":
        return {"action": "play_latest", "reply": reply or "Playing your latest briefing."}
    if action == "deep_dive" and data.get("topic"):
        return {"action": "deep_dive", "topic": str(data["topic"]), "reply": reply or "Setting up a deep dive."}
    return None


def interpret_cue_request(text: str, voices: list[dict], context: Optional[dict] = None) -> dict:
    """Returns an action dict; action == 'answer' means the caller should answer the question."""
    context = context or {}
    cleaned = strip_wake_phrase(text)
    result = _parse_deterministic(cleaned, voices)
    if result is None:
        result = _parse_with_llm(cleaned, voices, context)
    if result is None:
        result = {"action": "answer"}
    result["query"] = cleaned
    return result


def _recent_clusters(limit: int = 15):
    from backend.models import StoryCluster

    return (
        StoryCluster.query.order_by(StoryCluster.published_at.desc(), StoryCluster.relevance_score.desc())
        .limit(limit)
        .all()
    )


def answer_general_news_question(question: str) -> dict:
    """Answer a free-form question when no podcast story is in context, grounded in today's clustered stories."""
    from backend.services.news_intelligence import serialize_cluster

    clusters = [serialize_cluster(c, include_articles=True) for c in _recent_clusters()]
    if not clusters:
        return {
            "answer": "I don't have today's news loaded yet. Open News and tap Refresh, then ask me again.",
            "sources": [],
        }

    words = {w for w in re.findall(r"[a-z0-9]{3,}", question.lower())} - {
        "what", "whats", "the", "today", "news", "about", "tell", "with", "happening", "latest", "biggest", "story", "stories", "any", "there",
    }

    def score(c):
        text = f"{c.get('title', '')} {c.get('summary', '')} {c.get('category', '')}".lower()
        return sum(1 for w in words if w in text)

    ranked = sorted(clusters, key=score, reverse=True) if words else clusters
    focus = [c for c in ranked if score(c) > 0][:4] if words else []
    context_set = focus or clusters[:8]

    client = get_llm_client()
    if client.is_configured():
        ctx = "\n\n".join(
            f"[{i + 1}] {c['title']} ({c.get('category', '')}; {c.get('source_count', 1)} sources)\n{(c.get('summary') or '')[:600]}"
            for i, c in enumerate(context_set)
        )
        system = (
            "You are Cue, the friendly voice assistant in the Newscast app. Answer in 2-4 short sentences suitable for being read aloud. "
            "Use ONLY the news stories provided. If they don't cover the question, say so briefly and suggest a deep dive. No markdown."
        )
        text = client.generate_text(system, f"Today's stories:\n{ctx}\n\nQuestion: {question}", temperature=0.3, max_tokens=400)
        if text:
            sources = []
            for c in context_set[:3]:
                for s in (c.get("sources") or [])[:1]:
                    sources.append(s)
            return {"answer": text.strip(), "sources": sources}

    if focus:
        top = focus[0]
        answer = f"{top['title']}. {(top.get('summary') or '').strip()[:400]}"
        return {"answer": answer, "sources": (top.get("sources") or [])[:3]}

    lines = [f"{i + 1}. {c['title']}" for i, c in enumerate(clusters[:4])]
    return {"answer": "Here are today's top stories:\n" + "\n".join(lines), "sources": []}
