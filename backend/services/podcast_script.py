import re
import json
from datetime import date, datetime, timezone
from typing import Optional
from backend.services.llm_client import get_llm_client


def _target_word_count(duration_minutes: int) -> int:
    # Natural conversational narration ~145 words per minute
    return max(260, int(duration_minutes) * 145)


def generate_daily_podcast_script(clusters: list[dict], preferences: dict, duration_minutes: int) -> dict:
    """
    Generates a structured conversational daily podcast script:
    1. Introduction
    2. Top stories
    3. Additional developments
    4. Context and analysis
    5. Conclusion
    Returns {"title": str, "description": str, "segments": [ ... ]}
    """
    topics = preferences.get("topics") or ["World Affairs", "Technology"]
    narration_style = preferences.get("narration_style") or "Conversational"
    language = preferences.get("preferred_language") or "English"
    target_words = _target_word_count(duration_minutes)

    # Pick number of stories based on duration
    if duration_minutes <= 3:
        story_limit = min(4, len(clusters))
    elif duration_minutes <= 6:
        story_limit = min(5, len(clusters))
    elif duration_minutes <= 12:
        story_limit = min(7, len(clusters))
    else:
        story_limit = min(10, len(clusters))

    selected = clusters[:story_limit]
    today_label = datetime.now(timezone.utc).strftime("%B %d, %Y")

    llm = get_llm_client()
    if llm.is_configured() and selected:
        stories_context = "\n\n".join(
            f"Story #{idx+1} (cluster_id={c['id']} | category={c['category']} | primary_source={c['primary_source']} | published={c.get('published_at','')}):\n"
            f"Headline: {c['title']}\n"
            f"Summary: {c['summary']}\n"
            f"Background: {c.get('background','')}\n"
            f"Facts: {'; '.join(c.get('important_facts', [])[:4])}\n"
            f"Source Comparison: {c.get('source_comparison','')}"
            for idx, c in enumerate(selected)
        )
        system_prompt = (
            f"You are the host of Newscast, writing a natural, neutral, engaging news podcast script in {language}. "
            f"Narration style: {narration_style}. "
            "Avoid repetitive headline reading; connect related developments, explain unfamiliar terms clearly, "
            "maintain strict factual neutrality, and never invent details not present in the provided stories. "
            f"Target total length: approximately {target_words} words ({duration_minutes} minutes)."
        )
        focus = (preferences.get("focus") or "").strip()
        scope_line = (
            f"Create a focused episode for {today_label} about one story the listener asked for: \"{focus}\". "
            "Cover only reporting about it: what happened, who is affected, how sources differ, and what comes next. "
            "Go deeper rather than broader.\n"
            if focus
            else f"Create a daily briefing for {today_label} covering topics {', '.join(topics)}.\n"
        )
        user_prompt = (
            scope_line +
            "Structure the podcast into:\n"
            "1. Introduction (segment_type='intro')\n"
            "2. Top stories & Additional developments (one segment per story, segment_type='story', referencing cluster_id)\n"
            "3. Context and analysis connecting themes across the stories (segment_type='analysis')\n"
            "4. Conclusion (segment_type='conclusion')\n\n"
            "Return JSON with:\n"
            '- "title": a short, specific episode title (3-8 words) naming the one or two biggest stories, like a front-page headline. '
            'No date, and do not use the words Newscast, briefing, daily or podcast. Example: "Fed Holds Rates as Chip Stocks Slide"\n'
            '- "description": 1-2 sentence episode description\n'
            '- "segments": array of {"segment_type": "intro"|"story"|"analysis"|"conclusion", '
            '"cluster_id": int or null, "headline": string, "short_summary": string, "script_text": string}\n\n'
            f"Stories:\n{stories_context}"
        )
        ai_result = llm.generate_json(system_prompt, user_prompt, temperature=0.4, max_tokens=3600)
        if ai_result and isinstance(ai_result.get("segments"), list) and len(ai_result["segments"]) >= 3:
            cluster_map = {c["id"]: c for c in selected}
            enriched_segments = []
            for seg in ai_result["segments"]:
                cid = seg.get("cluster_id")
                c = cluster_map.get(cid)
                enriched_segments.append(
                    {
                        "segment_type": seg.get("segment_type", "story"),
                        "cluster_id": cid if c else None,
                        "headline": seg.get("headline") or (c["title"] if c else "Newscast Briefing"),
                        "short_summary": seg.get("short_summary") or (c["summary"] if c else ""),
                        "category": c["category"] if c else ("Analysis" if seg.get("segment_type") == "analysis" else "Briefing"),
                        "source": c["primary_source"] if c else "Newscast Editorial",
                        "published_at": c.get("published_at", "") if c else today_label,
                        "image_url": c.get("image_url", "") if c else "",
                        "original_url": (c.get("sources") or [{}])[0].get("original_url", "") if c else "",
                        "script_text": (seg.get("script_text") or "").strip(),
                    }
                )
            if any(s["script_text"] for s in enriched_segments):
                return {
                    "title": episode_name(enriched_segments, preferences.get("focus")),
                    "description": ai_result.get("description") or f"Personalised {duration_minutes}-minute briefing covering {', '.join(topics[:3])}.",
                    "segments": [s for s in enriched_segments if s["script_text"]],
                }

    # Structured conversational fallback grounded in real cluster content
    segments = []
    words_per_story = max(75, (target_words - 140) // max(1, len(selected) + 1))

    intro_topics = ", ".join(topics[:3])
    intro_text = (
        f"Welcome to Newscast for {today_label}. "
        f"Here is your personalised {duration_minutes}-minute briefing tailored around {intro_topics}. "
        f"We've gathered and cross-checked today's key developments across {len(selected)} major stories so you can catch up quickly and explore deeper whenever something catches your interest."
    )
    focus_topic = (preferences.get("focus") or "").strip()
    if focus_topic:
        intro_text = (
            f"Welcome to Newscast for {today_label}. "
            f"This {duration_minutes}-minute episode focuses on one story you asked about: {focus_topic}. "
            f"We've pulled together {len(selected)} reports on it so you can see what happened and how sources describe it."
        )
    segments.append(
        {
            "segment_type": "intro",
            "cluster_id": None,
            "headline": f"{focus_topic.capitalize()} — {today_label}" if focus_topic else f"Daily Briefing — {today_label}",
            "short_summary": f"Personalised {duration_minutes}-minute briefing across {intro_topics}.",
            "category": "Briefing",
            "source": "Newscast",
            "published_at": today_label,
            "image_url": selected[0].get("image_url", "") if selected else "",
            "original_url": "",
            "script_text": intro_text,
        }
    )

    for idx, c in enumerate(selected):
        lead_word = "Our top story" if idx == 0 else ("Next up" if idx < 3 else "Also developing today")
        facts = c.get("important_facts") or []
        fact_sentence = ""
        if facts and words_per_story > 110:
            fact_sentence = " " + " ".join(facts[:2])
        comp = c.get("source_comparison") or ""
        comp_sentence = f" {comp}" if comp and words_per_story > 95 else ""
        bg = c.get("background") or ""
        bg_sentence = f" {bg}" if bg and words_per_story > 140 else ""

        script = (
            f"{lead_word} in {c['category']}: {c['title']}. "
            f"{c['summary']}{fact_sentence}{bg_sentence}{comp_sentence}"
        ).strip()

        segments.append(
            {
                "segment_type": "story",
                "cluster_id": c["id"],
                "headline": c["title"],
                "short_summary": c["summary"][:280],
                "category": c["category"],
                "source": c["primary_source"],
                "published_at": c.get("published_at", ""),
                "image_url": c.get("image_url", ""),
                "original_url": (c.get("sources") or [{}])[0].get("original_url", ""),
                "script_text": script,
            }
        )

    categories_covered = list(dict.fromkeys(c["category"] for c in selected))
    analysis_text = (
        f"Stepping back to look at the bigger picture across {', '.join(categories_covered)}: "
        "today's reporting highlights how rapidly policy, technology, and global events intersect. "
        "Whenever you want more context on any of these stories, tap Explore This Story or ask a question with your voice."
    )
    segments.append(
        {
            "segment_type": "analysis",
            "cluster_id": None,
            "headline": "Context & Cross-Story Analysis",
            "short_summary": f"Connecting key themes across {', '.join(categories_covered)}.",
            "category": "Analysis",
            "source": "Newscast Editorial",
            "published_at": today_label,
            "image_url": "",
            "original_url": "",
            "script_text": analysis_text,
        }
    )

    conclusion_text = (
        "That wraps up your Newscast daily briefing. "
        "This episode is saved locally on your device for offline listening anytime. Thanks for tuning in."
    )
    segments.append(
        {
            "segment_type": "conclusion",
            "cluster_id": None,
            "headline": "Briefing Wrap-Up",
            "short_summary": "Saved locally for offline playback and follow-up deep dives.",
            "category": "Briefing",
            "source": "Newscast",
            "published_at": today_label,
            "image_url": "",
            "original_url": "",
            "script_text": conclusion_text,
        }
    )

    return {
        "title": episode_name(segments, preferences.get("focus")),
        "description": f"Focused {duration_minutes}-minute episode on {preferences.get('focus')}." if preferences.get("focus") else f"Personalised {duration_minutes}-minute news briefing covering {', '.join(topics[:4])}.",
        "segments": segments,
    }



def _shorten_headline(headline: str, limit: int = 60) -> str:
    h = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,40}$", "", (headline or "").strip())  # drop " - Source Name" suffixes
    if len(h) <= limit:
        return h
    cut = h[:limit].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "…"


SHORT_TOPIC_NAMES = {
    "Artificial Intelligence": "AI",
    "Technology": "Tech",
    "Business and Finance": "Business",
    "World Affairs": "World",
    "India News": "India",
}
STANDARD_TOPICS = {
    "Technology", "Artificial Intelligence", "Cybersecurity", "Science", "Business and Finance",
    "Politics", "World Affairs", "India News", "Sports", "Entertainment", "Health",
    "Environment", "Startups",
}
NON_TOPIC_CATEGORIES = {"briefing", "analysis", "news", ""}


def _parse_story_date(value) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")[:25]).date()
    except ValueError:
        pass
    for fmt in ("%B %d, %Y", "%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def format_date_span(days: list[date]) -> str:
    """'Dec 13', 'Dec 11–13' or 'Nov 30 – Dec 2'."""
    first, last = min(days), max(days)
    if first == last:
        return f"{first:%b} {first.day}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first:%b} {first.day}–{last.day}"
    return f"{first:%b} {first.day} – {last:%b} {last.day}"


def _topic_label(topics: list[str]) -> str:
    names = [SHORT_TOPIC_NAMES.get(t, t) for t in topics]
    if len(names) == 1:
        return f"{names[0]} Brief"
    if len(names) == 2:
        return f"{names[0]} & {names[1]} Brief"
    return "News Brief"


def _focus_label(focus: str) -> str:
    words = re.sub(r"\s+", " ", focus).strip().strip(".?!")
    small = {"a", "an", "the", "of", "on", "in", "and", "or", "for", "to", "at", "by", "with"}
    titled = " ".join(
        w if (w.isupper() and len(w) > 1) else (w.lower() if i and w.lower() in small else w[:1].upper() + w[1:])
        for i, w in enumerate(words.split(" "))
    )
    return _shorten_headline(titled) or titled[:60]


def episode_name(segments: list[dict], focus: Optional[str] = None, fallback_day: Optional[date] = None) -> str:
    """Name an episode by what it covers:
    one story focus  -> 'Passport Data Leak · Dec 11–13'
    1–2 topics       -> 'Sports Brief · Dec 13' / 'Tech & World Brief · Dec 13'
    3 or more topics -> 'News Brief · Dec 12–13'
    """
    stories = [s for s in segments if (s.get("segment_type") or "story") == "story"]
    days = [d for d in (_parse_story_date(s.get("published_at")) for s in stories) if d]
    span = format_date_span(days) if days else format_date_span([fallback_day or date.today()])

    topics: list[str] = []
    for s in stories:
        cat = (s.get("category") or "").strip()
        if cat.lower() not in NON_TOPIC_CATEGORIES and cat not in topics:
            topics.append(cat)
    if not focus and topics and not any(t in STANDARD_TOPICS for t in topics) and len(topics) == 1:
        focus = topics[0]  # focused episodes file their stories under the request itself
    if focus:
        return f"{_focus_label(focus)} · {span}"
    return f"{_topic_label(topics)} · {span}" if topics else f"News Brief · {span}"


def placeholder_name(topics: list[str], focus: Optional[str] = None) -> str:
    """Name shown while an episode is still being made (from what was asked for)."""
    span = format_date_span([date.today()])
    if focus:
        return f"{_focus_label(focus)} · {span}"
    return f"{_topic_label(list(topics or []))} · {span}" if topics and len(topics) <= 2 else f"News Brief · {span}"


def _episode_title(ai_title, clusters: list[dict]) -> str:
    """A title that says what's in the episode, e.g. 'Fed Holds Rates & more'. The date is shown separately."""
    title = re.sub(r"\s+", " ", str(ai_title or "")).strip().strip('"\'“”')
    if title and len(title) <= 80 and not re.search(r"\bnewscast\b|daily briefing", title, re.IGNORECASE):
        return title
    if clusters:
        lead = _shorten_headline(clusters[0].get("title") or "")
        if lead:
            return f"{lead} & more" if len(clusters) > 1 else lead
    return "Your News Briefing"
