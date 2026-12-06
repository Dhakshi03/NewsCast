import json
from typing import Optional

from backend.extensions import db
from backend.models import (
    AssistantConversation,
    AssistantMessage,
    Podcast,
    PodcastSegment,
    StoryCluster,
)
from backend.services.llm_client import get_llm_client
from backend.services.news_intelligence import serialize_cluster


def _get_or_create_conversation(user_id: int, podcast_id: Optional[int] = None) -> AssistantConversation:
    conv = None
    if podcast_id:
        conv = AssistantConversation.query.filter_by(user_id=user_id, podcast_id=podcast_id).first()
    if not conv:
        conv = AssistantConversation(
            user_id=user_id,
            podcast_id=podcast_id,
            title=f"Podcast Assistant #{podcast_id}" if podcast_id else "Newscast Assistant",
        )
        db.session.add(conv)
        db.session.commit()
    return conv


def answer_contextual_question(
    user_id: int,
    question: str,
    podcast_id: Optional[int] = None,
    segment_id: Optional[int] = None,
    current_time: Optional[float] = None,
    story_context: Optional[dict] = None,
) -> dict:
    """
    Answers a user question grounded in the active podcast story segment and its underlying sources.
    """
    segment = db.session.get(PodcastSegment, segment_id) if segment_id else None
    if not segment and podcast_id and current_time is not None:
        segment = (
            PodcastSegment.query.filter_by(podcast_id=podcast_id)
            .filter(PodcastSegment.start_time <= current_time, PodcastSegment.end_time >= current_time)
            .first()
        )
    if not segment and podcast_id:
        segment = (
            PodcastSegment.query.filter_by(podcast_id=podcast_id, segment_type="story")
            .order_by(PodcastSegment.segment_index.asc())
            .first()
        )

    cluster_data = None
    if segment and segment.cluster_id:
        cluster = db.session.get(StoryCluster, segment.cluster_id)
        if cluster:
            cluster_data = serialize_cluster(cluster, include_articles=True)

    # Fallback if user is playing an offline-cached episode whose segment metadata was passed from frontend
    if not cluster_data and story_context:
        cluster_data = {
            "title": story_context.get("headline", "Active News Story"),
            "summary": story_context.get("short_summary", ""),
            "background": "",
            "important_facts": [],
            "source_comparison": "",
            "sources": [
                {
                    "source": story_context.get("source", "Newscast"),
                    "headline": story_context.get("headline", ""),
                    "original_url": story_context.get("original_url", ""),
                }
            ],
        }

    conv = _get_or_create_conversation(user_id, podcast_id)
    user_msg = AssistantMessage(
        conversation_id=conv.id,
        role="user",
        content=question,
        context_segment_id=segment.id if segment else None,
    )
    db.session.add(user_msg)

    sources = (cluster_data or {}).get("sources") or []
    headline = (segment.headline if segment else None) or (cluster_data or {}).get("title") or "Current Story"

    llm = get_llm_client()
    answer_text = None

    if llm.is_configured():
        ctx_parts = [f"Active Story Headline: {headline}"]
        if segment and segment.script_text:
            ctx_parts.append(f"Narration Excerpt: {segment.script_text}")
        if cluster_data:
            if cluster_data.get("summary"):
                ctx_parts.append(f"Summary: {cluster_data['summary']}")
            if cluster_data.get("background"):
                ctx_parts.append(f"Background: {cluster_data['background']}")
            if cluster_data.get("important_facts"):
                ctx_parts.append("Key Facts:\n- " + "\n- ".join(cluster_data["important_facts"]))
            if cluster_data.get("source_comparison"):
                ctx_parts.append(f"Source Comparison: {cluster_data['source_comparison']}")
            if sources:
                src_lines = [f"- {s.get('source')}: {s.get('headline')} ({s.get('original_url','')})" for s in sources[:5]]
                ctx_parts.append("Sources:\n" + "\n".join(src_lines))

        system_prompt = (
            "You are Newscast's contextual news assistant. Answer the listener's question concisely and clearly "
            "using ONLY the provided story context and sources. If a detail is not in the provided reporting, state that clearly "
            "instead of guessing. Distinguish verified reporting from analytical explanation."
        )
        user_prompt = f"Context:\n{chr(10).join(ctx_parts)}\n\nListener Question: {question}"
        answer_text = llm.generate_text(system_prompt, user_prompt, temperature=0.3, max_tokens=650)

    if not answer_text:
        q_lower = question.lower()
        summary = (cluster_data or {}).get("summary") or (segment.short_summary if segment else "") or headline
        background = (cluster_data or {}).get("background") or ""
        facts = (cluster_data or {}).get("important_facts") or []
        comparison = (cluster_data or {}).get("source_comparison") or ""
        source_names = ", ".join(dict.fromkeys(s.get("source", "") for s in sources if s.get("source"))) or "the cited outlets"

        if "simpler" in q_lower or "beginner" in q_lower or "eli5" in q_lower:
            answer_text = (
                f"In simple terms, regarding **{headline}**: {summary} "
                f"This matters because it directly shapes developments in {(cluster_data or {}).get('category', 'this sector')}."
            )
        elif "before" in q_lower or "background" in q_lower or "history" in q_lower:
            answer_text = (
                f"Background on **{headline}**: {background or summary} "
                + (f"Earlier timeline notes: {facts[0]}" if facts else "")
            )
        elif "other source" in q_lower or "sources" in q_lower or "reporting" in q_lower:
            answer_text = (
                f"Source comparison for **{headline}**: {comparison or f'Currently covered by {source_names}.'} "
                + (f"Cited outlets: {source_names}." if sources else "")
            )
        elif "important" in q_lower or "implication" in q_lower or "why" in q_lower:
            answer_text = (
                f"Why **{headline}** matters: {summary} "
                + (" ".join(facts[:2]) if facts else "")
                + f" Based on reporting from {source_names}, you can launch a full Deep Dive for multi-source implications and perspectives."
            )
        else:
            answer_text = (
                f"About **{headline}**: {summary} "
                + (f"Key reported points: {' '.join(facts[:2])} " if facts else "")
                + (f"({comparison})" if comparison else f"(Reported by {source_names}.)")
            )

    bot_msg = AssistantMessage(
        conversation_id=conv.id,
        role="assistant",
        content=answer_text,
        context_segment_id=segment.id if segment else None,
        sources_json=json.dumps(sources[:5]),
    )
    db.session.add(bot_msg)
    db.session.commit()

    return {
        "conversation_id": conv.id,
        "story_headline": headline,
        "cluster_id": segment.cluster_id if segment else None,
        "answer": answer_text,
        "sources": sources[:5],
    }

