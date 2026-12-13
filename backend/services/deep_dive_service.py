import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from flask import current_app

from backend.services.audio_store import store_episode_audio
from backend.extensions import db
from backend.models import (
    AssistantConversation,
    AssistantMessage,
    DeepDiveArticle,
    DeepDivePodcast,
    DeepDiveSession,
    Podcast,
    StoryCluster,
)
from backend.preferences import get_or_create_preference
from backend.services.llm_client import get_llm_client
from backend.services.news_collector import fetch_article_body, search_live_sources_for_query
from backend.services.news_intelligence import serialize_cluster
from backend.services.podcast_sync import _persist_segments_and_sentences, serialize_podcast
from backend.services.tts_service import synthesize_podcast_segments


def infer_format_and_depth(
    user_query: str,
    requested_format: Optional[str] = None,
    requested_depth: Optional[str] = None,
    requested_duration: Optional[int] = None,
) -> dict:
    q = (user_query or "").lower()

    # Depth inference
    depth = (requested_depth or "").strip().lower()
    if depth not in {"beginner", "enthusiast", "expert"}:
        if any(k in q for k in ["beginner", "simple", "explain like", "basics", "easy to understand"]):
            depth = "beginner"
        elif any(k in q for k in ["expert", "industry", "risk assessment", "mitigation", "executive", "strategic", "deep technical"]):
            depth = "expert"
        else:
            depth = "enthusiast"

    # Duration extraction
    duration = requested_duration
    if not duration:
        dur_match = re.search(r"(\d+)\s*[- ]?\s*min", q)
        if dur_match:
            duration = max(2, min(30, int(dur_match.group(1))))
        elif "short" in q:
            duration = 3
        else:
            duration = 10

    # Format inference (explicit wins)
    fmt = (requested_format or "").strip().lower()
    if fmt in {"article", "podcast", "both"}:
        recommended = fmt
        explicit = True
    else:
        explicit = False
        wants_podcast = any(k in q for k in ["podcast", "listen", "audio", "episode", "narrate"])
        wants_read = any(k in q for k in ["article", "read", "written", "breakdown that i can read", "report"])
        if wants_podcast and wants_read:
            recommended = "both"
        elif wants_podcast:
            recommended = "podcast"
        elif wants_read:
            recommended = "article"
        else:
            recommended = "article"

    return {
        "depth_level": depth,
        "recommended_format": recommended,
        "explicit_format": explicit,
        "duration_minutes": int(duration),
    }


def _conduct_deep_dive_research(cluster: Optional[StoryCluster], title_hint: str, user_query: str) -> dict:
    base_sources = []
    timeline = []
    initial_summary = ""
    category = "Deep Dive"

    if cluster:
        c_data = serialize_cluster(cluster, include_articles=True)
        title = c_data["title"]
        category = c_data["category"]
        initial_summary = c_data["summary"]
        timeline.extend(c_data.get("timeline") or [])
        for art in c_data.get("articles") or []:
            base_sources.append(
                {
                    "source": art["source"],
                    "headline": art["headline"],
                    "original_url": art["original_url"],
                    "publication_date": art.get("publication_date", ""),
                    "snippet": art.get("content") or art.get("description") or "",
                }
            )
    else:
        title = title_hint or user_query or "News Deep Dive"

    # Search additional reputable sources live
    search_query = f"{title[:90]}"
    live_hits = search_live_sources_for_query(search_query, limit=6)
    seen_urls = {s["original_url"] for s in base_sources if s.get("original_url")}

    for hit in live_hits:
        if hit["original_url"] in seen_urls:
            continue
        seen_urls.add(hit["original_url"])
        base_sources.append(
            {
                "source": hit["source"],
                "headline": hit["headline"],
                "original_url": hit["original_url"],
                "publication_date": hit["publication_date"].isoformat() if hit.get("publication_date") else "",
                "snippet": hit.get("content") or hit.get("description") or "",
            }
        )

    # Enrich top 2 sources with extracted article body when snippet is short
    for src in base_sources[:2]:
        if len(src.get("snippet", "")) < 260 and src.get("original_url"):
            extracted = fetch_article_body(src["original_url"])
            if extracted:
                src["snippet"] = extracted[:2500]

    # Sort timeline entries chronologically if possible, else keep existing + add additional sources
    for src in base_sources[:6]:
        if not any(src["headline"][:40] in t.get("event", "") for t in timeline):
            date_label = (src.get("publication_date") or "")[:10] or "Recent"
            timeline.append({"date": date_label, "event": f"{src['source']}: {src['headline']}"})

    unique_outlets = list(dict.fromkeys(s["source"] for s in base_sources if s.get("source")))
    if len(unique_outlets) > 1:
        source_comparison = (
            f"Research draws from {len(base_sources)} reports across {len(unique_outlets)} outlets "
            f"({', '.join(unique_outlets[:5])}). Cross-referencing highlights core verified events alongside outlet-specific framing."
        )
    elif unique_outlets:
        source_comparison = (
            f"Primary reporting comes from {unique_outlets[0]}. Additional independent corroboration should be monitored as the story develops."
        )
    else:
        source_comparison = "Based on the user-provided topic and available indexed reporting."

    research_context = {
        "topic_title": title,
        "category": category,
        "user_query": user_query,
        "initial_summary": initial_summary,
        "source_count": len(base_sources),
        "outlets": unique_outlets,
        "sources": base_sources[:10],
        "timeline": timeline[:10],
        "source_comparison": source_comparison,
    }
    return research_context


def generate_article_for_session(session_obj: DeepDiveSession) -> DeepDiveArticle:
    research = json.loads(session_obj.research_context_json or "{}")
    sources = json.loads(session_obj.sources_json or "[]")
    timeline = json.loads(session_obj.timeline_json or "[]")
    depth = session_obj.depth_level
    title = session_obj.title
    user_query = session_obj.user_query

    llm = get_llm_client()
    sections = None

    if llm.is_configured():
        sources_blob = "\n\n".join(
            f"[{idx+1}] {s.get('source')} | {s.get('publication_date','')[:10]} | {s.get('original_url','')}\n"
            f"Headline: {s.get('headline')}\n"
            f"Excerpt: {(s.get('snippet') or '')[:900]}"
            for idx, s in enumerate(sources[:6])
        )
        depth_guidance = {
            "beginner": "Use plain, accessible language, define technical terms, focus on who/what/why it matters.",
            "enthusiast": "Provide rich analytical and technical detail, mechanisms, context, and cross-source nuances.",
            "expert": "Provide rigorous domain analysis, structural/infrastructure implications, risk assessment, and strategic takeaways.",
        }.get(depth, "Provide balanced analytical depth.")

        system_prompt = (
            "You are an investigative news researcher for Newscast. "
            f"Audience depth: {depth}. {depth_guidance} "
            "Strictly base facts on the provided sources. Do NOT invent unverified statistics, attributions, or quotes. "
            "Clearly distinguish established facts, multi-source reporting, conflicting/unverified claims, and analytical interpretation."
        )
        user_prompt = (
            f"Topic: {title}\nUser Focus: {user_query or 'Comprehensive deep dive'}\n\n"
            "Return JSON with:\n"
            '- "headline": compelling, accurate article headline\n'
            '- "introduction": 1-2 paragraphs\n'
            '- "background": historical/contextual background\n'
            '- "detailed_explanation": thorough explanation tailored to the requested depth\n'
            '- "important_developments": bullet-point breakdown or narrative of key events\n'
            '- "facts_and_figures": verified facts, dates, figures explicitly supported by sources (with source attribution)\n'
            '- "different_perspectives": comparison of reporting angles, stakeholders, or conflicting/unverified claims\n'
            '- "implications": short- and long-term implications\n'
            '- "conclusion": concise synthesis\n\n'
            f"Sources:\n{sources_blob}"
        )
        sections = llm.generate_json(system_prompt, user_prompt, temperature=0.25, max_tokens=3200)

    if not sections or not sections.get("introduction"):
        snippets = [s.get("snippet", "") for s in sources if s.get("snippet")]
        lead_summary = research.get("initial_summary") or (snippets[0][:450] if snippets else title)
        outlets_str = ", ".join(research.get("outlets") or ["Newscast Research"])

        depth_intro = {
            "beginner": "This beginner-friendly guide breaks down what happened, key concepts, and why this story matters.",
            "enthusiast": "This deep-dive analysis examines the technical and contextual mechanics across multiple reporting outlets.",
            "expert": "This executive and technical brief evaluates systemic implications, evidence strength, and risk considerations.",
        }.get(depth, "")

        facts_lines = []
        for s in sources[:5]:
            first_sent = (s.get("snippet") or s.get("headline") or "").split(". ")[0].strip()
            if first_sent:
                facts_lines.append(f"- **{s.get('source', 'Source')}**: {first_sent}.")
        timeline_lines = [f"- **{t.get('date', 'Recent')}**: {t.get('event', '')}" for t in timeline[:6]]

        sections = {
            "headline": f"Deep Dive: {title}",
            "introduction": f"{lead_summary}\n\n{depth_intro}",
            "background": (
                f"Developments surrounding **{title}** build on ongoing reporting across {outlets_str}. "
                + (snippets[1][:400] if len(snippets) > 1 else "Earlier coverage established the core actors and regulatory or technical backdrop.")
            ),
            "detailed_explanation": (
                f"Focused on your request (*{user_query or 'Complete exploration'}*, depth: **{depth}**):\n\n"
                + ("\n\n".join(sn[:500] for sn in snippets[:3]) if snippets else lead_summary)
            ),
            "important_developments": "\n".join(timeline_lines) if timeline_lines else f"- Initial reporting by {outlets_str}.",
            "facts_and_figures": "\n".join(facts_lines) if facts_lines else "- Refer to the original source links below for primary figures.",
            "different_perspectives": (
                f"{session_obj.source_comparison}\n\n"
                "**Reporting vs. Interpretation:** The factual timeline above reflects direct source dispatches, whereas broader implications remain an evolving analytical assessment."
            ),
            "implications": (
                f"At a **{depth}** level, observers are tracking operational continuity, policy or market response, "
                "and whether follow-up disclosures confirm single-source claims."
            ),
            "conclusion": (
                f"Overall, **{title}** remains an active story corroborated across {len(sources)} collected source item(s). "
                "You can ask follow-up questions below or generate a dedicated audio deep-dive podcast from this same research."
            ),
        }

    refs_md = "\n".join(
        f"{idx+1}. [{s.get('source', 'Source')} — {s.get('headline', '')}]({s.get('original_url', '#')})"
        for idx, s in enumerate(sources[:10])
    ) or "No external references attached."

    article_md = (
        f"# {sections.get('headline', title)}\n\n"
        f"## Introduction\n{sections.get('introduction', '')}\n\n"
        f"## Background\n{sections.get('background', '')}\n\n"
        f"## Detailed Explanation\n{sections.get('detailed_explanation', '')}\n\n"
        f"## Important Developments\n{sections.get('important_developments', '')}\n\n"
        f"## Relevant Facts and Figures\n{sections.get('facts_and_figures', '')}\n\n"
        f"## Different Perspectives\n{sections.get('different_perspectives', '')}\n\n"
        f"## Implications\n{sections.get('implications', '')}\n\n"
        f"## Conclusion\n{sections.get('conclusion', '')}\n\n"
        f"## Original Source References\n{refs_md}\n"
    )

    article = DeepDiveArticle(
        session_id=session_obj.id,
        headline=sections.get("headline", title)[:490],
        content_markdown=article_md,
        sections_json=json.dumps(sections),
        sources_json=json.dumps(sources[:10]),
    )
    db.session.add(article)
    db.session.commit()
    return article


def _build_deep_dive_podcast_script(session_obj: DeepDiveSession, duration_minutes: int) -> dict:
    research = json.loads(session_obj.research_context_json or "{}")
    sources = json.loads(session_obj.sources_json or "[]")
    timeline = json.loads(session_obj.timeline_json or "[]")
    depth = session_obj.depth_level
    title = session_obj.title
    target_words = max(260, duration_minutes * 145)

    llm = get_llm_client()
    if llm.is_configured():
        sources_blob = "\n".join(
            f"- {s.get('source')}: {s.get('headline')} — {(s.get('snippet') or '')[:500]}"
            for s in sources[:6]
        )
        system_prompt = (
            f"You are writing a dedicated {duration_minutes}-minute deep-dive podcast script (~{target_words} words) "
            f"for a {depth}-level listener. Maintain factual rigor and cite sources naturally."
        )
        user_prompt = (
            f"Topic: {title}\nUser Request: {session_obj.user_query}\n\n"
            "Create 6 segments in JSON:\n"
            "1. intro: Introduction to the subject\n"
            "2. story: Background and context\n"
            "3. story: Detailed explanation\n"
            "4. story: Related developments & source comparison\n"
            "5. analysis: Implications\n"
            "6. conclusion: Conclusion\n\n"
            'Return JSON: {"title": string, "description": string, "segments": [{"segment_type": string, "headline": string, "short_summary": string, "script_text": string}]}\n\n'
            f"Sources:\n{sources_blob}"
        )
        ai_res = llm.generate_json(system_prompt, user_prompt, temperature=0.35, max_tokens=3200)
        if ai_res and isinstance(ai_res.get("segments"), list) and len(ai_res["segments"]) >= 4:
            enriched = []
            for seg in ai_res["segments"]:
                if not (seg.get("script_text") or "").strip():
                    continue
                enriched.append(
                    {
                        "segment_type": seg.get("segment_type", "story"),
                        "cluster_id": session_obj.cluster_id,
                        "headline": seg.get("headline") or title,
                        "short_summary": seg.get("short_summary") or research.get("initial_summary", ""),
                        "category": research.get("category", "Deep Dive"),
                        "source": ", ".join((research.get("outlets") or ["Newscast"])[:2]),
                        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                        "image_url": "",
                        "original_url": (sources[0].get("original_url", "") if sources else ""),
                        "script_text": seg["script_text"].strip(),
                    }
                )
            if enriched:
                return {
                    "title": ai_res.get("title") or f"Deep Dive: {title}",
                    "description": ai_res.get("description") or f"{duration_minutes}-minute {depth} deep dive on {title}.",
                    "segments": enriched,
                }

    outlets_str = ", ".join((research.get("outlets") or ["multiple sources"])[:4])
    summary = research.get("initial_summary") or title
    snippets = [s.get("snippet", "") for s in sources if s.get("snippet")]
    timeline_str = " ".join(f"On {t.get('date', 'record')}, {t.get('event', '')}." for t in timeline[:3])
    primary_url = sources[0].get("original_url", "") if sources else ""

    segments_spec = [
        (
            "intro",
            f"Deep Dive Intro: {title}",
            f"Welcome to this dedicated {duration_minutes}-minute Newscast Deep Dive. Today we're examining {title}, tailored to a {depth} level of detail based on reporting from {outlets_str}.",
        ),
        (
            "story",
            "Background & Context",
            f"To understand how we got here: {summary} {timeline_str}".strip(),
        ),
        (
            "story",
            "Detailed Explanation",
            f"Let's look closely at the core details. {(snippets[0][:650] if snippets else summary)} "
            + (f"Additional reporting notes: {snippets[1][:450]}" if len(snippets) > 1 else ""),
        ),
        (
            "story",
            "Source Comparison & Developments",
            f"{session_obj.source_comparison} When comparing coverage across {outlets_str}, we separate verified milestones from early single-source claims.",
        ),
        (
            "analysis",
            "Implications & What Comes Next",
            f"From a {depth} perspective, this development highlights key operational, strategic, and policy questions to watch over the coming weeks.",
        ),
        (
            "conclusion",
            "Deep Dive Wrap-Up",
            f"That concludes our deep dive on {title}. Both this episode and its source references remain saved locally in your Newscast library.",
        ),
    ]

    return {
        "title": f"Deep Dive ({duration_minutes}m): {title[:220]}",
        "description": f"Dedicated {duration_minutes}-minute {depth} podcast exploring {title}.",
        "segments": [
            {
                "segment_type": stype,
                "cluster_id": session_obj.cluster_id,
                "headline": head,
                "short_summary": summary[:260],
                "category": research.get("category", "Deep Dive"),
                "source": outlets_str,
                "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "image_url": "",
                "original_url": primary_url,
                "script_text": body,
            }
            for stype, head, body in segments_spec
        ],
    }


def _run_deep_dive_podcast_pipeline(app, podcast_id: int, session_id: int, duration_minutes: int, voice: str):
    with app.app_context():
        podcast = db.session.get(Podcast, podcast_id)
        session_obj = db.session.get(DeepDiveSession, session_id)
        if not podcast or not session_obj:
            return
        try:
            podcast.status = "processing"
            podcast.progress_stage = "Writing deep-dive script"
            podcast.progress_percent = 35
            db.session.commit()

            script_bundle = _build_deep_dive_podcast_script(session_obj, duration_minutes)
            podcast.title = script_bundle["title"][:290]
            podcast.description = script_bundle["description"][:1500]
            pre_segments = [
                {**seg, "segment_index": idx, "start_time": 0.0, "end_time": 0.0}
                for idx, seg in enumerate(script_bundle["segments"])
            ]
            _persist_segments_and_sentences(podcast, pre_segments, [])
            podcast.progress_stage = "Synthesizing deep-dive audio"
            podcast.progress_percent = 70
            db.session.commit()

            out_path = Path(app.config["AUDIO_CACHE_DIR"]) / f"podcast_{podcast.id}.mp3"
            tts_res = synthesize_podcast_segments(script_bundle["segments"], voice, out_path)

            _persist_segments_and_sentences(podcast, tts_res["segments"], tts_res["sentences"])
            podcast.audio_filename = f"podcast_{podcast.id}.mp3"
            store_episode_audio(podcast, out_path)
            podcast.actual_duration_seconds = tts_res["total_duration_seconds"]
            podcast.status = "completed"
            podcast.progress_stage = "Ready"
            podcast.progress_percent = 100
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            podcast = db.session.get(Podcast, podcast_id)
            if podcast:
                podcast.status = "failed"
                podcast.progress_stage = "Failed"
                podcast.error_message = str(exc)[:1000]
                db.session.commit()


def generate_podcast_for_session(
    session_obj: DeepDiveSession,
    duration_minutes: Optional[int] = None,
    voice: Optional[str] = None,
    run_sync: bool = False,
) -> DeepDivePodcast:
    pref = get_or_create_preference(session_obj.user_id)
    dur = int(duration_minutes or 10)
    selected_voice = (voice or pref.preferred_voice or "en-US-AndrewNeural").strip()

    podcast = Podcast(
        user_id=session_obj.user_id,
        title=f"Deep Dive ({dur}m): {session_obj.title[:220]}",
        description=f"Dedicated {dur}-minute {session_obj.depth_level} deep dive.",
        podcast_type="deep_dive",
        status="pending",
        progress_stage="Queued",
        progress_percent=10,
        requested_duration_minutes=dur,
        voice=selected_voice,
        narration_style=pref.narration_style,
        topics_json=json.dumps(["Deep Dive"]),
    )
    db.session.add(podcast)
    db.session.flush()

    dd_pod = DeepDivePodcast(
        session_id=session_obj.id,
        podcast_id=podcast.id,
        duration_minutes=dur,
        voice=selected_voice,
    )
    db.session.add(dd_pod)
    db.session.commit()

    is_serverless = bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))
    app_obj = current_app._get_current_object()
    if run_sync or is_serverless:
        _run_deep_dive_podcast_pipeline(app_obj, podcast.id, session_obj.id, dur, selected_voice)
        db.session.refresh(podcast)
    else:
        t = threading.Thread(
            target=_run_deep_dive_podcast_pipeline,
            args=(app_obj, podcast.id, session_obj.id, dur, selected_voice),
            daemon=True,
        )
        t.start()

    return dd_pod


def create_deep_dive_session(
    user_id: int,
    user_query: str = "",
    cluster_id: Optional[int] = None,
    podcast_id: Optional[int] = None,
    title: Optional[str] = None,
    requested_format: Optional[str] = None,
    requested_depth: Optional[str] = None,
    requested_duration: Optional[int] = None,
    voice: Optional[str] = None,
    run_sync: bool = False,
) -> DeepDiveSession:
    cluster = db.session.get(StoryCluster, cluster_id) if cluster_id else None
    inferred = infer_format_and_depth(user_query, requested_format, requested_depth, requested_duration)

    research = _conduct_deep_dive_research(cluster, title or "", user_query)
    session_title = (title or research["topic_title"] or user_query or "News Deep Dive")[:490]

    session_obj = DeepDiveSession(
        user_id=user_id,
        cluster_id=cluster.id if cluster else None,
        podcast_id=podcast_id,
        title=session_title,
        user_query=user_query or "Comprehensive deep dive",
        depth_level=inferred["depth_level"],
        recommended_format=inferred["recommended_format"],
        research_context_json=json.dumps(research),
        sources_json=json.dumps(research["sources"]),
        timeline_json=json.dumps(research["timeline"]),
        source_comparison=research["source_comparison"],
    )
    db.session.add(session_obj)
    db.session.commit()

    # Auto-generate requested format if specified or inferred clearly
    fmt = inferred["recommended_format"]
    if fmt in {"article", "both"}:
        generate_article_for_session(session_obj)
    if fmt in {"podcast", "both"}:
        generate_podcast_for_session(
            session_obj,
            duration_minutes=inferred["duration_minutes"],
            voice=voice,
            run_sync=run_sync,
        )

    db.session.refresh(session_obj)
    return session_obj


def ask_deep_dive_followup(session_obj: DeepDiveSession, question: str) -> dict:
    """Follow-up Q&A reusing existing research context without re-running web research."""
    research = json.loads(session_obj.research_context_json or "{}")
    sources = json.loads(session_obj.sources_json or "[]")

    conv = AssistantConversation.query.filter_by(user_id=session_obj.user_id, deep_dive_id=session_obj.id).first()
    if not conv:
        conv = AssistantConversation(
            user_id=session_obj.user_id,
            deep_dive_id=session_obj.id,
            title=f"Deep Dive: {session_obj.title[:220]}",
        )
        db.session.add(conv)
        db.session.flush()

    db.session.add(AssistantMessage(conversation_id=conv.id, role="user", content=question))

    llm = get_llm_client()
    answer = None
    if llm.is_configured():
        src_text = "\n".join(
            f"- {s.get('source')}: {s.get('headline')} — {(s.get('snippet') or '')[:500]}"
            for s in sources[:6]
        )
        system_prompt = (
            f"You are continuing a {session_obj.depth_level}-level deep dive on '{session_obj.title}'. "
            "Use the existing research context below. Be accurate, clear, and cite sources."
        )
        user_prompt = f"Research Context:\n{src_text}\n\nFollow-up Question: {question}"
        answer = llm.generate_text(system_prompt, user_prompt, temperature=0.25, max_tokens=900)

    if not answer:
        snippets = [s.get("snippet", "") for s in sources if s.get("snippet")]
        outlets = ", ".join((research.get("outlets") or ["collected sources"])[:4])
        answer = (
            f"Based on our existing deep-dive research on **{session_obj.title}** ({session_obj.depth_level} depth, sources: {outlets}): "
            + (snippets[0][:520] if snippets else research.get("initial_summary", ""))
            + "\n\nNote: You can also click **Generate Podcast** or **Generate Article** from this same research session without restarting."
        )

    db.session.add(
        AssistantMessage(
            conversation_id=conv.id,
            role="assistant",
            content=answer,
            sources_json=json.dumps(sources[:5]),
        )
    )
    db.session.commit()

    return {"answer": answer, "conversation_id": conv.id, "sources": sources[:5]}


def serialize_deep_dive(session_obj: DeepDiveSession, include_details: bool = False) -> dict:
    sources = json.loads(session_obj.sources_json or "[]")
    timeline = json.loads(session_obj.timeline_json or "[]")
    data = {
        "id": session_obj.id,
        "cluster_id": session_obj.cluster_id,
        "podcast_id": session_obj.podcast_id,
        "title": session_obj.title,
        "user_query": session_obj.user_query,
        "depth_level": session_obj.depth_level,
        "recommended_format": session_obj.recommended_format,
        "source_comparison": session_obj.source_comparison,
        "source_count": len(sources),
        "has_article": len(session_obj.articles) > 0,
        "has_podcast": len(session_obj.podcasts) > 0,
        "created_at": session_obj.created_at.isoformat() if session_obj.created_at else None,
        "updated_at": session_obj.updated_at.isoformat() if session_obj.updated_at else None,
    }
    if include_details:
        data["sources"] = sources
        data["timeline"] = timeline
        data["articles"] = [
            {
                "id": a.id,
                "headline": a.headline,
                "content_markdown": a.content_markdown,
                "sections": json.loads(a.sections_json or "{}"),
                "sources": json.loads(a.sources_json or "[]"),
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in session_obj.articles
        ]
        linked_podcasts = []
        for ddp in session_obj.podcasts:
            pod = db.session.get(Podcast, ddp.podcast_id)
            if pod:
                linked_podcasts.append(serialize_podcast(pod, include_details=True))
        data["podcasts"] = linked_podcasts

        conv = AssistantConversation.query.filter_by(
            user_id=session_obj.user_id, deep_dive_id=session_obj.id
        ).first()
        data["messages"] = (
            [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in conv.messages
            ]
            if conv
            else []
        )
    return data

