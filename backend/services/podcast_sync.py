import hashlib
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from flask import current_app

from backend.extensions import db
from backend.models import NewsArticle, Podcast, PodcastSegment, StoryCluster, TranscriptSentence
from backend.preferences import get_or_create_preference, serialize_preferences
from backend.services.audio_store import store_episode_audio
from backend.services.news_collector import collect_news_for_preferences, collect_news_for_query
from backend.services.news_intelligence import cluster_and_rank_articles, serialize_cluster
from backend.services.podcast_script import episode_name, generate_daily_podcast_script, placeholder_name
from backend.services.tts_service import synthesize_podcast_segments


def build_generation_fingerprint(user_id: int, prefs: dict, duration_minutes: int, voice: str) -> str:
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H")
    raw = json.dumps(
        {
            "user_id": user_id,
            "topics": sorted(prefs.get("topics") or []),
            "duration": duration_minutes,
            "voice": voice,
            "style": prefs.get("narration_style"),
            "bucket": today_str,
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def serialize_podcast(podcast: Podcast, include_details: bool = False) -> dict:
    try:
        topics = json.loads(podcast.topics_json or "[]")
    except Exception:
        topics = []

    data = {
        "id": podcast.id,
        "title": podcast.title,
        "description": podcast.description,
        "podcast_type": podcast.podcast_type,
        "status": podcast.status,
        "progress_stage": podcast.progress_stage,
        "progress_percent": podcast.progress_percent,
        "error_message": podcast.error_message,
        "requested_duration_minutes": podcast.requested_duration_minutes,
        "actual_duration_seconds": podcast.actual_duration_seconds,
        "voice": podcast.voice,
        "narration_style": podcast.narration_style,
        "topics": topics,
        "audio_url": f"/api/podcasts/{podcast.id}/audio" if podcast.audio_filename else None,
        "created_at": podcast.created_at.isoformat() if podcast.created_at else None,
    }
    if include_details:
        data["script_text"] = podcast.script_text
        data["segments"] = [
            {
                "id": s.id,
                "cluster_id": s.cluster_id,
                "segment_index": s.segment_index,
                "segment_type": s.segment_type,
                "headline": s.headline,
                "short_summary": s.short_summary,
                "category": s.category,
                "source": s.source,
                "published_at": s.published_at,
                "image_url": s.image_url,
                "original_url": s.original_url,
                "script_text": s.script_text,
                "start_time": s.start_time,
                "end_time": s.end_time,
            }
            for s in podcast.segments
        ]
        data["sentences"] = [
            {
                "id": st.id,
                "segment_id": st.segment_id,
                "sentence_index": st.sentence_index,
                "text": st.text,
                "start_time": st.start_time,
                "end_time": st.end_time,
                "word_timings": json.loads(st.word_timings_json or "[]"),
            }
            for st in podcast.sentences
        ]
    return data


def _persist_segments_and_sentences(podcast: Podcast, timed_segments: list[dict], timed_sentences: list[dict]):
    # Sentences point at segments, so they must go first (Postgres enforces this).
    TranscriptSentence.query.filter_by(podcast_id=podcast.id).delete()
    PodcastSegment.query.filter_by(podcast_id=podcast.id).delete()
    db.session.flush()

    seg_id_by_idx = {}
    full_script_parts = []
    for seg in timed_segments:
        row = PodcastSegment(
            podcast_id=podcast.id,
            cluster_id=seg.get("cluster_id"),
            segment_index=seg["segment_index"],
            segment_type=seg.get("segment_type", "story"),
            headline=seg["headline"][:490],
            short_summary=seg.get("short_summary", "")[:1500],
            category=seg.get("category", "News")[:95],
            source=seg.get("source", "Newscast")[:155],
            published_at=str(seg.get("published_at", ""))[:75],
            image_url=seg.get("image_url", "")[:990],
            original_url=seg.get("original_url", "")[:990],
            script_text=seg.get("script_text", ""),
            start_time=float(seg.get("start_time", 0.0)),
            end_time=float(seg.get("end_time", 0.0)),
        )
        db.session.add(row)
        db.session.flush()
        seg_id_by_idx[seg["segment_index"]] = row.id
        full_script_parts.append(seg.get("script_text", ""))

    for idx, sent in enumerate(timed_sentences):
        row = TranscriptSentence(
            podcast_id=podcast.id,
            segment_id=seg_id_by_idx.get(sent.get("segment_index")),
            sentence_index=idx,
            text=sent["text"],
            start_time=float(sent["start_time"]),
            end_time=float(sent["end_time"]),
            word_timings_json=json.dumps(sent.get("word_timings", [])),
        )
        db.session.add(row)

    podcast.script_text = "\n\n".join(full_script_parts)


# The server gives an episode up to 5 minutes (vercel.json maxDuration). Anything still
# "generating" well after that was cut off and will never finish.
STALLED_AFTER = timedelta(minutes=7)


def expire_stalled_jobs(user_id: int) -> int:
    cutoff = datetime.now(timezone.utc) - STALLED_AFTER
    stalled = (
        Podcast.query.filter_by(user_id=user_id)
        .filter(Podcast.status.in_(["pending", "processing"]))
        .all()
    )
    count = 0
    for p in stalled:
        created = p.created_at if p.created_at.tzinfo else p.created_at.replace(tzinfo=timezone.utc)
        if created < cutoff:
            p.status = "failed"
            p.progress_stage = "Timed out"
            p.error_message = "This episode took too long and was stopped. Try again, or pick a shorter length."
            count += 1
    if count:
        db.session.commit()
    return count


def refresh_episode_names(podcasts: list[Podcast]) -> None:
    """Give older episodes (named 'Newscast Daily Briefing — …' etc.) a name from what they cover."""
    changed = False
    for p in podcasts:
        if p.podcast_type != "daily" or p.status != "completed" or " · " in (p.title or ""):
            continue
        segs = PodcastSegment.query.filter_by(podcast_id=p.id).order_by(PodcastSegment.segment_index).all()
        if not segs:
            continue
        p.title = episode_name(
            [{"segment_type": s.segment_type, "category": s.category, "published_at": s.published_at} for s in segs],
            fallback_day=p.created_at.date() if p.created_at else None,
        )[:290]
        changed = True
    if changed:
        db.session.commit()


def rebuild_episode_audio(podcast: Podcast) -> bool:
    """Re-voice an episode from its saved script when its audio file was lost.

    Episodes made before audio was stored in the database only had their MP3 on one
    server's temporary disk. The script is still saved, so the same narration can be made again.
    """
    from flask import current_app

    rows = (
        PodcastSegment.query.filter_by(podcast_id=podcast.id)
        .order_by(PodcastSegment.segment_index)
        .all()
    )
    segments = [
        {
            "cluster_id": r.cluster_id,
            "segment_type": r.segment_type,
            "headline": r.headline,
            "short_summary": r.short_summary or "",
            "category": r.category or "News",
            "source": r.source or "Newscast",
            "published_at": r.published_at or "",
            "image_url": r.image_url or "",
            "original_url": r.original_url or "",
            "script_text": r.script_text or "",
        }
        for r in rows
    ]
    if not any(s["script_text"].strip() for s in segments):
        return False

    filename = podcast.audio_filename or f"podcast_{podcast.id}.mp3"
    out_path = Path(current_app.config["AUDIO_CACHE_DIR"]) / filename
    tts_result = synthesize_podcast_segments(segments, podcast.voice or "en-US-AndrewNeural", out_path)
    _persist_segments_and_sentences(podcast, tts_result["segments"], tts_result["sentences"])
    podcast.audio_filename = filename
    podcast.actual_duration_seconds = tts_result["total_duration_seconds"]
    store_episode_audio(podcast, out_path)
    db.session.commit()
    return True


def run_daily_podcast_pipeline(
    app,
    podcast_id: int,
    user_id: int,
    duration_minutes: int,
    voice: str,
    cluster_ids: Optional[list[int]] = None,
    topics_override: Optional[list[str]] = None,
    focus: Optional[str] = None,
):
    with app.app_context():
        podcast = db.session.get(Podcast, podcast_id)
        if not podcast:
            return

        try:
            pref = get_or_create_preference(user_id)
            prefs = serialize_preferences(pref)
            if topics_override:
                prefs["topics"] = list(topics_override)
            if focus:
                prefs["focus"] = focus

            podcast.status = "processing"
            podcast.progress_stage = "Collecting latest news"
            podcast.progress_percent = 15
            db.session.commit()

            if cluster_ids:
                selected_clusters = [db.session.get(StoryCluster, cid) for cid in cluster_ids]
                clusters = [c for c in selected_clusters if c is not None]
            elif focus:
                # One specific story: search for it instead of using the topic feeds.
                articles = collect_news_for_query(focus)
                if not articles:
                    raise RuntimeError(f"I couldn't find recent reporting on \"{focus}\". Try different words.")
                podcast.progress_stage = "Clustering & verifying sources"
                podcast.progress_percent = 35
                db.session.commit()
                focus_prefs = {**prefs, "topics": [], "excluded_topics": [], "news_freshness_hours": 24 * 7,
                               "geo_coverage": {"worldwide": True}}
                clusters = cluster_and_rank_articles(articles, focus_prefs, max_clusters=4 if duration_minutes <= 6 else 6)
            else:
                recent_article_cutoff = datetime.now(timezone.utc) - timedelta(minutes=20)
                topics_list = prefs.get("topics") or []
                cached_articles = (
                    NewsArticle.query.filter(NewsArticle.fetched_at >= recent_article_cutoff)
                    .filter(NewsArticle.category.in_(topics_list) if topics_list else True)
                    .order_by(NewsArticle.publication_date.desc())
                    .limit(30)
                    .all()
                )
                if len(cached_articles) >= 6:
                    articles = cached_articles
                else:
                    articles = collect_news_for_preferences(
                        topics_list,
                        prefs.get("geo_coverage"),
                        max_per_feed=4,
                    )
                    if not articles:
                        articles = NewsArticle.query.order_by(NewsArticle.publication_date.desc()).limit(30).all()

                podcast.progress_stage = "Clustering & verifying sources"
                podcast.progress_percent = 35
                db.session.commit()

                cluster_target = 6 if duration_minutes <= 5 else (8 if duration_minutes <= 12 else 11)
                clusters = cluster_and_rank_articles(articles, prefs, max_clusters=cluster_target)

            serialized_clusters = [serialize_cluster(c) for c in clusters]
            if not serialized_clusters:
                raise RuntimeError("No news stories matched your current preferences. Try expanding topics or freshness.")

            podcast.progress_stage = "Writing personalised script"
            podcast.progress_percent = 55
            db.session.commit()

            script_bundle = generate_daily_podcast_script(serialized_clusters, prefs, duration_minutes)
            podcast.title = script_bundle["title"][:290]
            podcast.description = script_bundle["description"][:1500]
            podcast.topics_json = json.dumps(list(dict.fromkeys(c["category"] for c in serialized_clusters))[:6])

            # Save script segments before TTS so content is preserved even if TTS encounters a transient failure
            pre_segments = [
                {**seg, "segment_index": idx, "start_time": 0.0, "end_time": 0.0}
                for idx, seg in enumerate(script_bundle["segments"])
            ]
            _persist_segments_and_sentences(podcast, pre_segments, [])
            db.session.commit()

            podcast.progress_stage = "Synthesizing narration audio"
            podcast.progress_percent = 70
            db.session.commit()

            audio_dir = Path(app.config["AUDIO_CACHE_DIR"])
            filename = f"podcast_{podcast.id}.mp3"
            out_path = audio_dir / filename

            def _update_tts_progress(done_cnt: int, total_cnt: int):
                if total_cnt <= 0:
                    return
                pct = 70 + int((done_cnt / total_cnt) * 20)
                podcast.progress_stage = f"Synthesizing narration audio ({done_cnt}/{total_cnt})"
                podcast.progress_percent = min(90, pct)
                db.session.commit()

            tts_result = synthesize_podcast_segments(
                script_bundle["segments"],
                voice,
                out_path,
                on_progress=_update_tts_progress,
            )

            podcast.progress_stage = "Synchronising cards & transcript"
            podcast.progress_percent = 92
            db.session.commit()

            _persist_segments_and_sentences(podcast, tts_result["segments"], tts_result["sentences"])
            podcast.audio_filename = filename
            store_episode_audio(podcast, out_path)
            podcast.actual_duration_seconds = tts_result["total_duration_seconds"]
            podcast.status = "completed"
            podcast.progress_stage = "Ready"
            podcast.progress_percent = 100
            podcast.error_message = ""
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            podcast = db.session.get(Podcast, podcast_id)
            if podcast:
                podcast.status = "failed"
                podcast.progress_stage = "Failed"
                podcast.error_message = str(exc)[:1000]
                db.session.commit()


def start_daily_podcast_job(
    user_id: int,
    duration_minutes: Optional[int] = None,
    voice: Optional[str] = None,
    topics: Optional[list[str]] = None,
    force: bool = False,
    cluster_ids: Optional[list[int]] = None,
    run_sync: bool = False,
    focus: Optional[str] = None,
) -> tuple[Podcast, bool]:
    pref = get_or_create_preference(user_id)
    prefs = serialize_preferences(pref)
    focus = (focus or "").strip()[:160] or None
    if topics:
        prefs["topics"] = list(topics)
    if focus:
        prefs["topics"] = [focus]

    dur = int(duration_minutes or prefs.get("podcast_duration_minutes") or 5)
    selected_voice = (voice or prefs.get("preferred_voice") or "en-US-AndrewNeural").strip()
    fingerprint = build_generation_fingerprint(user_id, prefs, dur, selected_voice)

    expire_stalled_jobs(user_id)

    if not force and not cluster_ids:
        recent_cutoff = datetime.now(timezone.utc) - timedelta(minutes=25)
        existing = (
            Podcast.query.filter_by(user_id=user_id, podcast_type="daily", generation_fingerprint=fingerprint)
            .filter(Podcast.status == "completed")
            .filter(Podcast.created_at >= recent_cutoff)
            .order_by(Podcast.created_at.desc())
            .first()
        )
        if existing:
            return existing, True

    podcast = Podcast(
        user_id=user_id,
        title=placeholder_name(topics, focus),
        description=f"Generating {dur}-minute personalised briefing...",
        podcast_type="daily",
        status="pending",
        progress_stage="Queued",
        progress_percent=5,
        requested_duration_minutes=dur,
        voice=selected_voice,
        narration_style=prefs.get("narration_style") or "Conversational",
        topics_json=json.dumps([focus] if focus else (prefs.get("topics") or [])),
        generation_fingerprint=fingerprint,
    )
    db.session.add(podcast)
    db.session.commit()

    is_serverless = bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))
    app_obj = current_app._get_current_object()
    if run_sync or is_serverless:
        run_daily_podcast_pipeline(app_obj, podcast.id, user_id, dur, selected_voice, cluster_ids, topics, focus)
        db.session.refresh(podcast)
    else:
        t = threading.Thread(
            target=run_daily_podcast_pipeline,
            args=(app_obj, podcast.id, user_id, dur, selected_voice, cluster_ids, topics, focus),
            daemon=True,
        )
        t.start()

    return podcast, False

