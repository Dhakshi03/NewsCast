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


NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "twenty five": 25, "thirty": 30,
    "forty": 40, "forty five": 45, "a couple of": 2, "a few": 3,
}
NUMBER_WORD_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(k) for k in NUMBER_WORDS), key=len, reverse=True)) + r")(?=[\s-]*min)"
)


def _parse_generate(low: str, voices: list[dict]) -> Optional[dict]:
    low = NUMBER_WORD_RE.sub(lambda m: str(NUMBER_WORDS[m.group(1)]), low.replace("-", " "))
    wants_generate = re.search(r"\b(generate|create|make|build|prepare|produce|cook up|whip up|give me|i want|get me)\b", low)
    about_podcast = re.search(r"\b(podcast|briefing|episode|bulletin|news ?cast|rundown)\b", low)
    bare_with_length = len(low.split()) <= 6 and re.search(r"\d+\s*(?:min|mins|minute|minutes)\b", low) and "?" not in low
    if not about_podcast or not (wants_generate or bare_with_length):
        return None

    duration = None
    dur = re.search(r"(\d+)\s*(?:min|mins|minute|minutes)\b", low)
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
            phrase = m.group(1).strip(" .?!")
            if len(phrase.split()) >= 4 and not any(a in phrase for a in TOPIC_ALIASES if len(a) > 3 and phrase == a):
                # "a podcast about the passport details of politicians being exposed": one specific story.
                return {
                    "action": "generate_podcast",
                    "params": {"topics": None, "focus": phrase, "duration_minutes": duration, "voice": _match_voice(low, voices), "force": False},
                    "reply": f"On it! Making an episode about {phrase}.",
                }
            parts = [_normalize_topic(p) for p in re.split(r",|\band\b|&|\bplus\b", m.group(1))]
            parts = [p for p in parts if p]
            if parts:
                topics = list(dict.fromkeys(parts))
        if not topics:
            # "a 3 minute sports briefing": known topics named anywhere in the request.
            found = []
            for alias, name in sorted(TOPIC_ALIASES.items(), key=lambda kv: -len(kv[0])):
                if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", low) and name not in found:
                    found.append(name)
            negated = {TOPIC_ALIASES[a] for a in TOPIC_ALIASES if re.search(rf"\b(?:no|not|without|except|skip)\s+{re.escape(a)}\b", low)}
            topics = [t for t in found if t not in negated] or None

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


# Words that mean a request needs real understanding (dates, conditions, questions, follow-ups),
# so the quick keyword matcher must not act on it.
NUANCE_RE = re.compile(
    r"\b(yesterday|tomorrow|tonight|last (?:week|month|night|year|time)|next (?:week|month)|ago|earlier|"
    r"jan(?:uary)?|feb(?:ruary)?|march|apr(?:il)?|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"20\d\d|\d{1,2}(?:st|nd|rd|th)|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|"
    r"instead|again|that one|same as|previous|don'?t|do not|without|except|not|can you|could you|would you|"
    r"is it possible|possible|how|why|what if|should|if)\b",
    re.IGNORECASE,
)
DATE_RE = re.compile(
    r"\b(yesterday|tomorrow|last (?:week|month|year)|next (?:week|month)|\d+ days? ago|"
    r"(?:jan(?:uary)?|feb(?:ruary)?|march|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s*\d{1,2}|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|20\d\d)\b",
    re.IGNORECASE,
)

PLAYBACK_LABELS = {
    "pause": "Paused.",
    "resume": "Resuming.",
    "next_story": "Skipping to the next story.",
    "prev_story": "Going back a story.",
    "repeat_story": "Repeating this story.",
    "rewind_15": "Rewinding 15 seconds.",
    "forward_15": "Jumping ahead 15 seconds.",
}


def _parse_fast(text: str) -> Optional[dict]:
    """Instant handling for short, unambiguous commands (playback, opening a page)."""
    low = re.sub(r"\s+", " ", text.lower()).strip(" .!")
    if len(low.split()) > 7 or NUANCE_RE.search(low) or "?" in low:
        return None
    parsed = parse_local_voice_command(text)
    if parsed["type"] == "playback":
        reply = PLAYBACK_LABELS.get(parsed["action"]) or f"Speed set to {parsed.get('value')}x."
        return {"action": "playback", "command": parsed, "reply": reply}
    if re.search(r"\b(play|listen to|resume)\b.*\b(latest|last|today'?s?|recent|my)\b.*\b(podcast|briefing|episode)\b", low):
        return {"action": "play_latest", "reply": "Playing your latest briefing."}
    return _parse_navigation(low)


def _parse_keywords(text: str, voices: list[dict]) -> Optional[dict]:
    """Backup interpreter for when no LLM is available (or it fails)."""
    low = re.sub(r"\s+", " ", text.lower()).strip()
    gen = _parse_generate(low, voices)
    if gen:
        if DATE_RE.search(low) and not re.search(r"\btoday'?s?\b", low):
            return {
                "action": "reply",
                "reply": (
                    "I can only build briefings from the latest news, so I can't make one for a past or future date. "
                    "I can make today's briefing, or set up a deep dive on a story from that time."
                ),
            }
        return gen
    deep = re.search(r"\bdeep ?dive\s+(?:on|into|about)\s+(.+)$", low)
    if deep:
        topic = deep.group(1).strip(" .?!")
        return {"action": "deep_dive", "topic": topic, "reply": f"Setting up a deep dive on {topic}."}
    return _parse_fast(text)


CAPABILITIES = """What Cue can do inside Newscast:
- generate_podcast: make a NEW audio news briefing from the LATEST news (collected right now from live feeds).
  Options: topics (broad categories), focus (ONE specific story/event/person to build the whole episode around,
  found by searching recent news), duration_minutes (1-45), voice (one of the listed voice ids). Unset options use the user's saved defaults.
  It CANNOT make a briefing for a past or future date, and cannot fetch old news archives.
- deep_dive: research one story/topic in depth (article + optional long podcast). Works for any subject, including past events, using current reporting about it.
- navigate: open a page. Routes: dashboard (Today's briefing), discover (news feed), my-podcasts (library), my-deep-dives, settings, player.
- playback: control the episode that is playing: pause, resume, next_story, prev_story, repeat_story, rewind_15, forward_15, set_speed (0.5-2.0).
- play_latest: play the most recent finished episode.
- answer: answer ANY question: current events, general knowledge, explanations, definitions, how-tos, advice, opinions on the news.
  Set search to 1-5 key search words when the answer depends on recent or current events (no dates, no words like news/today/latest; else null), and
  about_episode to true only when they ask about the episode/story they are listening to right now ("this", "that story").
- reply: talk directly: small talk, questions about Cue/the app, a short clarifying question when the request is ambiguous,
  or explain politely when something isn't possible and offer the closest thing you CAN do."""


def _format_history(history: list) -> str:
    lines = []
    for m in (history or [])[-8:]:
        role = "User" if m.get("role") == "user" else "Cue"
        text = str(m.get("text") or "").strip().replace("\n", " ")
        if text:
            lines.append(f"{role}: {text[:300]}")
    return "\n".join(lines) or "(none)"


def _parse_with_llm(text: str, voices: list[dict], context: dict) -> Optional[dict]:
    client = get_llm_client()
    if not client.is_configured():
        return None
    prefs = context.get("prefs") or {}
    voice_list = ", ".join(f"{v['name']} = {v['id']} ({v.get('accent', '')}, {v.get('gender', '')})" for v in voices)
    default_voice = next((v["name"] for v in voices if v["id"] == prefs.get("preferred_voice")), "Andrew")
    system = (
        "You are Cue, the voice assistant of Newscast, a personalised AI news-podcast app. "
        "Decide what the user wants and respond with ONE JSON object:\n"
        '{"action": "generate_podcast|deep_dive|navigate|playback|play_latest|answer|reply", '
        '"topics": [..] or null, "focus": string or null, "duration_minutes": int or null, "voice": voice id or null, "force_new": bool, '
        '"search": string or null, "about_episode": bool, "topic": string or null, "route": string or null, "playback_action": string or null, "speed": number or null, '
        '"reply": "one or two short, warm, spoken-style sentences (no markdown) saying what you are doing, or your answer"}\n\n'
        f"{CAPABILITIES}\n\n"
        "Rules: Read the WHOLE request, including dates, conditions and negations. "
        "Use generate_podcast ONLY when the user explicitly asks you to make/generate/create/produce a podcast, episode or briefing, "
        "or says yes to your offer to make one (check the conversation). A polite 'can you make my podcast' counts as asking. "
        "Questions or curiosity about a story ('tell me about X', 'what's happening with X', 'anything new on X?') are answer, never generate_podcast. "
        "When unsure, choose answer. "
        "If they ask for something impossible (e.g. a podcast for a specific past date), use action reply: say clearly it isn't possible and why in a few words, "
        "and offer the closest alternative (today's briefing, or a deep dive on that period's story). "
        "Use the conversation so far for follow-ups like 'make it 10 minutes instead' or 'yes, do that'. "
        "If they want an episode about a specific story, event, person or incident (e.g. 'politicians' passport details being leaked'), "
        "put a short news-search phrase for it in focus (e.g. 'politicians passport details leak') and leave topics null; never widen it into a broad topic. "
        "Fill topics/duration_minutes/voice ONLY with what the user asked for (map descriptions like 'British female' to a voice id); "
        "leave them null to keep defaults. force_new is true only if they explicitly ask for a fresh/another/regenerated episode. "
        "Any question (news or not) is answer; 'tell me more' or 'explain' about a story is answer too. Use deep_dive only when they explicitly ask for a deep dive. "
        "Never state news facts in reply; use answer for those."
    )
    user = (
        f"Today's date: {context.get('today') or 'unknown'}\n"
        f"Current page: {context.get('route') or 'unknown'}; podcast playing: {bool(context.get('is_playing'))}\n"
        f"User defaults: topics={prefs.get('topics') or []}, duration={prefs.get('podcast_duration_minutes') or 5} min, voice={default_voice}\n"
        f"Voices: {voice_list}\n\n"
        f"Conversation so far:\n{_format_history(context.get('history'))}\n\n"
        f"User now says: {text}"
    )
    data = client.generate_json(system, user, temperature=0.15, max_tokens=900)
    if not isinstance(data, dict):
        return None

    action = data.get("action")
    reply = (data.get("reply") or "").strip()
    if action == "generate_podcast":
        topics = data.get("topics")
        topics = [t for t in (_normalize_topic(str(x)) for x in topics) if t] or None if isinstance(topics, list) else None
        dur = data.get("duration_minutes")
        try:
            dur = max(1, min(45, int(dur))) if dur else None
        except (TypeError, ValueError):
            dur = None
        voice = data.get("voice") if any(v["id"] == data.get("voice") for v in voices) else None
        focus = str(data.get("focus") or "").strip()[:160] or None
        if focus:
            topics = None
        return {
            "action": "generate_podcast",
            "params": {"topics": topics, "focus": focus, "duration_minutes": dur, "voice": voice, "force": bool(data.get("force_new"))},
            "reply": reply or "Generating your briefing.",
        }
    if action == "navigate" and data.get("route") in ROUTES:
        return {"action": "navigate", "route": data["route"], "reply": reply or f"Opening {ROUTES[data['route']]}."}
    if action == "playback" and data.get("playback_action") in {*PLAYBACK_LABELS, "set_speed"}:
        cmd = {"type": "playback", "action": data["playback_action"]}
        if data["playback_action"] == "set_speed":
            try:
                cmd["value"] = min(2.0, max(0.5, float(data.get("speed") or 1.0)))
            except (TypeError, ValueError):
                cmd["value"] = 1.0
        return {"action": "playback", "command": cmd, "reply": reply or "Okay."}
    if action == "play_latest":
        return {"action": "play_latest", "reply": reply or "Playing your latest briefing."}
    if action == "deep_dive" and data.get("topic"):
        return {"action": "deep_dive", "topic": str(data["topic"]), "reply": reply or "Setting up a deep dive."}
    if action == "reply" and reply:
        return {"action": "reply", "reply": reply}
    if action in ("answer", "answer_news"):
        search = str(data.get("search") or "").strip()[:150] or None
        return {"action": "answer", "search": search, "about_episode": bool(data.get("about_episode"))}
    return None


def _generation_summary(params: dict, voices: list[dict], prefs: dict) -> str:
    topics = [params["focus"]] if params.get("focus") else (params.get("topics") or prefs.get("topics") or [])
    dur = params.get("duration_minutes") or prefs.get("podcast_duration_minutes") or 5
    voice_id = params.get("voice") or prefs.get("preferred_voice")
    voice = next((v["name"] for v in voices if v["id"] == voice_id), "Andrew")
    topic_txt = ", ".join(topics[:4]) + (f" +{len(topics) - 4}" if len(topics) > 4 else "") if topics else "Your topics"
    return f"{topic_txt} · {dur} min · {voice}"


def interpret_cue_request(text: str, voices: list[dict], context: Optional[dict] = None) -> dict:
    """Returns an action dict; action == 'answer' means the caller should answer it as a news question."""
    context = context or {}
    cleaned = strip_wake_phrase(text)
    result = _parse_fast(cleaned) or _parse_with_llm(cleaned, voices, context) or _parse_keywords(cleaned, voices)
    if result is None:
        result = {"action": "answer"}
    if result["action"] == "generate_podcast":
        result["summary"] = _generation_summary(result.get("params") or {}, voices, context.get("prefs") or {})
    result["query"] = cleaned
    return result


def _recent_clusters(limit: int = 15):
    from backend.models import StoryCluster

    return (
        StoryCluster.query.order_by(StoryCluster.published_at.desc(), StoryCluster.relevance_score.desc())
        .limit(limit)
        .all()
    )


def answer_general_news_question(
    question: str, search: Optional[str] = None, history: Optional[list] = None, today: str = "", spoken: bool = False
) -> dict:
    """Answer any question. Uses today's stories or a fresh news search when it's about current events,
    and general knowledge otherwise."""
    from backend.services.news_collector import collect_news_for_query, focus_keywords
    from backend.services.news_intelligence import serialize_cluster

    clusters = [serialize_cluster(c, include_articles=True) for c in _recent_clusters()]
    words = set(focus_keywords(search or question)) - {"what", "whats", "today", "tell", "happening", "biggest", "any", "there"}

    def score(c):
        text = f"{c.get('title', '')} {c.get('summary', '')} {c.get('category', '')}".lower()
        return sum(1 for w in words if w in text)

    matched = [c for c in sorted(clusters, key=score, reverse=True) if score(c) >= (max(1, len(words) // 2) if search else max(2, len(words) // 2))][:4] if words else []
    news_items = [
        {"title": c["title"], "summary": (c.get("summary") or "")[:600], "source": c.get("primary_source", ""),
         "sources": (c.get("sources") or [])[:1]}
        for c in matched
    ]
    if search and len(news_items) < 2:
        try:
            for a in collect_news_for_query(search, days=14, limit=6):
                news_items.append({"title": a.headline, "summary": (a.description or "")[:500], "source": a.source,
                                   "sources": [{"source": a.source, "headline": a.headline, "original_url": a.original_url}]})
        except Exception:
            pass
    if not news_items and not search and re.search(r"\b(news|headlines|today|happening|top stories)\b", question.lower()):
        news_items = [{"title": c["title"], "summary": (c.get("summary") or "")[:400], "source": c.get("primary_source", ""),
                       "sources": (c.get("sources") or [])[:1]} for c in clusters[:6]]

    # Offer (never auto-start) a podcast when the question is about a news story.
    offer_focus = None
    if search and news_items:
        offer_focus = search
    elif matched:
        offer_focus = " ".join(focus_keywords(question)[:6]) or None

    client = get_llm_client()
    if client.is_configured():
        ctx = "\n\n".join(f"[{i + 1}] {n['title']} ({n['source']})\n{n['summary']}" for i, n in enumerate(news_items[:6]))
        style = (
            "This will be read aloud: reply in 2-4 natural spoken sentences, no lists or symbols. "
            if spoken
            else "Reply like a friendly, smart chat assistant: clear and conversational, usually 2-3 short paragraphs "
            "(under about 150 words). Use a simple list with '- ' only when it genuinely helps. No markdown headings, bold or links. "
        )
        system = (
            "You are Cue, the warm, curious and knowledgeable assistant in the Newscast app. Talk like a helpful friend: "
            "answer the question directly first, then add useful context. "
            + style
            + "If news reports are provided and relevant, base current facts on them and mention sources naturally. "
            "Otherwise answer from your own knowledge. For fast-changing facts you can't confirm from the reports, say briefly that it may have changed. "
            "Never make up news events. "
            + (
                "Finish with one short, friendly question asking if they'd like you to make a quick podcast episode about this story."
                if offer_focus
                else "Don't offer to make podcasts."
            )
        )
        user = (
            f"Today's date: {today or 'unknown'}\n"
            f"Conversation so far:\n{_format_history(history)}\n\n"
            + (f"Recent news reports:\n{ctx}\n\n" if ctx else "No news reports matched this question.\n\n")
            + f"Question: {question}"
        )
        text = client.generate_text(system, user, temperature=0.4, max_tokens=700)
        if text:
            sources = [s for n in news_items[:3] for s in n["sources"]] if news_items else []
            return {"answer": text.strip(), "sources": sources, "offer": {"focus": offer_focus} if offer_focus else None}

    if news_items:
        top = news_items[0]
        return {"answer": f"{top['title']}. {top['summary'][:400]}", "sources": top["sources"]}
    if clusters:
        lines = [f"{i + 1}. {c['title']}" for i, c in enumerate(clusters[:4])]
        return {"answer": "I can't look that up right now. Here are today's top stories:\n" + "\n".join(lines), "sources": []}
    return {"answer": "I can't answer that right now. Please try again in a moment.", "sources": []}
