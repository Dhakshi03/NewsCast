import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Optional

from backend.extensions import db
from backend.models import ClusterArticle, NewsArticle, StoryCluster
from backend.services.llm_client import get_llm_client
from backend.services.news_collector import fetch_preview_image

_STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "this",
    "that", "it", "its", "will", "can", "has", "have", "had", "not", "new", "after",
}


def _ensure_utc(dt: Optional[datetime]) -> datetime:
    if not dt:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", (text or "").lower()).strip()


def filter_articles_by_preferences(articles: list[NewsArticle], preferences: dict) -> list[NewsArticle]:
    topics = {t.lower() for t in (preferences.get("topics") or [])}
    excluded = [e.lower() for e in (preferences.get("excluded_topics") or []) if e.strip()]
    freshness_hours = int(preferences.get("news_freshness_hours") or 48)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=freshness_hours)

    geo = preferences.get("geo_coverage") or {}
    geo_terms = {
        str(x).lower()
        for key in ("cities", "states", "countries")
        for x in (geo.get(key) or [])
        if x
    }
    worldwide = bool(geo.get("worldwide", True))

    filtered = []
    seen_titles = set()

    for art in articles:
        pub = _ensure_utc(art.publication_date)
        if pub < cutoff:
            continue

        haystack = f"{art.headline} {art.description} {art.category}".lower()
        if any(ex in haystack for ex in excluded):
            continue

        norm_title = _normalize_text(art.headline)
        if norm_title in seen_titles:
            continue
        seen_titles.add(norm_title)

        # Topic filter (if topics selected, match category or keyword overlap)
        topic_match = not topics or (art.category or "").lower() in topics or any(t in haystack for t in topics)
        if not topic_match:
            continue

        # Geo filter
        art_geo = (art.geo_tag or "Worldwide").lower()
        geo_match = worldwide or art_geo == "worldwide" or any(g in art_geo or g in haystack for g in geo_terms)
        if not geo_match:
            continue

        filtered.append(art)

    # If strict freshness/filter left too few articles, relax freshness window slightly
    if len(filtered) < 4 and articles:
        for art in articles:
            haystack = f"{art.headline} {art.description} {art.category}".lower()
            if any(ex in haystack for ex in excluded):
                continue
            norm_title = _normalize_text(art.headline)
            if norm_title in seen_titles:
                continue
            seen_titles.add(norm_title)
            filtered.append(art)
            if len(filtered) >= 12:
                break

    return filtered


def _compute_similarity_matrix(articles: list[NewsArticle]):
    docs = [f"{a.headline}. {a.description}" for a in articles]
    n = len(docs)
    if n < 2:
        return None

    tokenized = []
    df: Counter = Counter()
    for doc in docs:
        words = [w for w in _normalize_text(doc).split() if len(w) > 2 and w not in _STOP_WORDS]
        bigrams = [f"{words[i]}_{words[i+1]}" for i in range(len(words) - 1)]
        terms = words + bigrams
        tokenized.append(terms)
        for t in set(terms):
            df[t] += 1

    vectors: list[dict[str, float]] = []
    norms: list[float] = []
    for terms in tokenized:
        tf = Counter(terms)
        vec = {}
        sq_sum = 0.0
        for term, cnt in tf.items():
            idf = math.log((n + 1) / (df[term] + 1)) + 1.0
            val = cnt * idf
            vec[term] = val
            sq_sum += val * val
        vectors.append(vec)
        norms.append(math.sqrt(sq_sum) or 1.0)

    matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        matrix[i][i] = 1.0
        vi = vectors[i]
        for j in range(i + 1, n):
            vj = vectors[j]
            dot = sum(val * vj.get(t, 0.0) for t, val in vi.items())
            sim = dot / (norms[i] * norms[j])
            matrix[i][j] = sim
            matrix[j][i] = sim
    return matrix


def _summarize_cluster_with_ai_or_rules(cluster_articles: list[NewsArticle]) -> dict:
    primary = cluster_articles[0]
    sources = list(dict.fromkeys(a.source for a in cluster_articles if a.source))
    multi_source = len(sources) > 1

    llm = get_llm_client()
    if llm.is_configured():
        articles_blob = "\n\n".join(
            f"[Source: {a.source} | Published: {_ensure_utc(a.publication_date).strftime('%Y-%m-%d %H:%M UTC')} | URL: {a.original_url}]\n"
            f"Headline: {a.headline}\n"
            f"Summary: {a.description}\n"
            f"Content: {(a.content or '')[:800]}"
            for a in cluster_articles[:5]
        )
        system_prompt = (
            "You are a neutral, factual news intelligence analyst. "
            "Consolidate the provided articles reporting on the same event. "
            "Do NOT invent any facts, figures, or quotes not present in the sources. "
            "Distinguish facts corroborated across sources from single-source or unverified claims."
        )
        user_prompt = (
            f"Analyze these {len(cluster_articles)} article(s) and return JSON with keys:\n"
            '- "title": concise consolidated headline\n'
            '- "summary": 2-3 sentence factual summary\n'
            '- "background": 2 sentence context/background\n'
            '- "important_facts": array of 3-5 concise verified bullet points\n'
            '- "timeline": array of {"date": string, "event": string}\n'
            '- "related_developments": array of strings\n'
            '- "source_comparison": 1-2 sentences comparing coverage across sources\n'
            '- "confirmed_vs_unverified": {"confirmed": [strings], "unverified": [strings]}\n\n'
            f"Articles:\n{articles_blob}"
        )
        result = llm.generate_json(system_prompt, user_prompt, temperature=0.2, max_tokens=750)
        if result and result.get("title") and result.get("summary"):
            return result

    # Deterministic, non-fabricated fallback grounded strictly in source articles
    descriptions = []
    facts = []
    timeline = []
    for art in cluster_articles[:4]:
        if art.description and art.description not in descriptions:
            descriptions.append(art.description)
        pub_str = _ensure_utc(art.publication_date).strftime("%b %d, %H:%M UTC")
        timeline.append({"date": pub_str, "event": f"{art.source}: {art.headline}"})
        snippet = (art.description or art.headline).split(". ")[0].strip()
        if snippet:
            facts.append(f"{snippet} (reported by {art.source}).")

    summary_text = descriptions[0] if descriptions else primary.headline
    if len(descriptions) > 1:
        second = descriptions[1].split(". ")[0].strip()
        if second and second.lower() not in summary_text.lower():
            summary_text = f"{summary_text} Additionally, {second}."

    if multi_source:
        comparison = (
            f"Covered by {len(sources)} sources ({', '.join(sources[:4])}). "
            "Core event details align across initial dispatches, while individual outlets emphasize different angles."
        )
        confirmed = facts[:2]
        unverified = facts[2:4] if len(facts) > 2 else ["Further independent verification pending beyond initial reports."]
    else:
        comparison = f"Currently reported primarily by {primary.source}; cross-source corroboration is still developing."
        confirmed = [f"Initial reporting published by {primary.source} on {_ensure_utc(primary.publication_date).strftime('%b %d, %Y')}."]
        unverified = facts[:2]

    return {
        "title": primary.headline,
        "summary": summary_text[:900],
        "background": f"This development falls under {primary.category} ({primary.geo_tag or 'Worldwide'} coverage) and stems from recent reporting by {', '.join(sources[:3])}.",
        "important_facts": facts[:5],
        "timeline": timeline,
        "related_developments": [a.headline for a in cluster_articles[1:4]],
        "source_comparison": comparison,
        "confirmed_vs_unverified": {
            "confirmed": confirmed,
            "unverified": unverified,
        },
    }


def _fill_missing_images(scored_groups) -> None:
    """Many feeds ship no pictures: borrow each story's link-preview image from its article page."""
    targets = []
    for _score, group in scored_groups:
        arts = [a for a, _ in group]
        if not any(a.image_url for a in arts):
            targets.append(arts)
    if not targets:
        return
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(lambda arts: fetch_preview_image(arts[0].original_url), targets[:14]))
    for arts, img in zip(targets, found):
        if img:
            arts[0].image_url = img


def cluster_and_rank_articles(
    articles: list[NewsArticle],
    preferences: dict,
    similarity_threshold: float = 0.28,
    max_clusters: int = 16,
) -> list[StoryCluster]:
    """Deduplicates, clusters semantically related articles, summarizes, and ranks StoryClusters."""
    filtered = filter_articles_by_preferences(articles, preferences)
    if not filtered:
        return []

    # Sort newest first
    filtered.sort(key=lambda a: _ensure_utc(a.publication_date), reverse=True)
    filtered = filtered[:45]

    sim_matrix = _compute_similarity_matrix(filtered)
    n = len(filtered)
    assigned = [False] * n
    groups: list[list[tuple[NewsArticle, float]]] = []

    for i in range(n):
        if assigned[i]:
            continue
        assigned[i] = True
        group = [(filtered[i], 1.0)]
        for j in range(i + 1, n):
            if assigned[j]:
                continue
            sim = float(sim_matrix[i][j]) if sim_matrix is not None else 0.0
            # Secondary word-overlap check for short headlines
            words_i = set(_normalize_text(filtered[i].headline).split()) - {"the", "and", "for", "with", "that", "from", "this"}
            words_j = set(_normalize_text(filtered[j].headline).split()) - {"the", "and", "for", "with", "that", "from", "this"}
            overlap = len(words_i & words_j) / max(1, min(len(words_i), len(words_j)))
            if sim >= similarity_threshold or overlap >= 0.55:
                assigned[j] = True
                group.append((filtered[j], max(sim, overlap)))
        groups.append(group)

    topics_lower = {t.lower() for t in (preferences.get("topics") or [])}
    geo = preferences.get("geo_coverage") or {}
    geo_terms = {
        str(x).lower()
        for key in ("cities", "states", "countries")
        for x in (geo.get(key) or [])
        if x
    }

    now = datetime.now(timezone.utc)
    scored_groups = []
    for group in groups:
        lead_art = group[0][0]
        age_hours = max(0.5, (now - _ensure_utc(lead_art.publication_date)).total_seconds() / 3600.0)
        freshness_score = max(0.2, 1.0 / (1.0 + age_hours / 18.0))
        corroboration_bonus = min(1.5, 0.35 * (len({a.source for a, _ in group}) - 1))
        topic_bonus = 0.6 if (lead_art.category or "").lower() in topics_lower else 0.1
        geo_bonus = 0.35 if any(g in (lead_art.geo_tag or "").lower() or g in lead_art.headline.lower() for g in geo_terms) else 0.0
        image_bonus = 0.15 if any(a.image_url for a, _ in group) else 0.0
        total_score = round(freshness_score + corroboration_bonus + topic_bonus + geo_bonus + image_bonus, 3)
        scored_groups.append((total_score, group))

    scored_groups.sort(key=lambda x: x[0], reverse=True)
    scored_groups = scored_groups[:max_clusters]

    clusters: list[StoryCluster] = []
    pending_intel: list[tuple[float, list[NewsArticle]]] = []

    for score, group in scored_groups:
        arts = [a for a, _ in group]
        primary = arts[0]

        # Reuse existing cluster if the primary article is already clustered in a recent StoryCluster
        existing_link = ClusterArticle.query.filter_by(article_id=primary.id).first()
        if existing_link:
            existing_cluster = db.session.get(StoryCluster, existing_link.cluster_id)
            if existing_cluster:
                existing_cluster.relevance_score = score
                clusters.append(existing_cluster)
                continue

        pending_intel.append((score, group))

    # Summarize new clusters concurrently so LLM calls don't serialize
    intel_results = {}
    if pending_intel:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {
                idx: pool.submit(_summarize_cluster_with_ai_or_rules, [a for a, _ in grp])
                for idx, (_, grp) in enumerate(pending_intel)
            }
            for idx, fut in futs.items():
                try:
                    intel_results[idx] = fut.result()
                except Exception:
                    arts = [a for a, _ in pending_intel[idx][1]]
                    intel_results[idx] = {
                        "title": arts[0].headline,
                        "summary": arts[0].description,
                        "background": "",
                        "important_facts": [],
                        "timeline": [],
                        "related_developments": [],
                        "source_comparison": f"Reported by {arts[0].source}.",
                        "confirmed_vs_unverified": {"confirmed": [], "unverified": []},
                    }

    _fill_missing_images(pending_intel)

    for idx, (score, group) in enumerate(pending_intel):
        arts = [a for a, _ in group]
        primary = arts[0]
        intel = intel_results[idx]
        image_url = next((a.image_url for a in arts if a.image_url), "")
        cluster = StoryCluster(
            title=intel.get("title", primary.headline)[:490],
            summary=intel.get("summary", primary.description)[:2000],
            background=intel.get("background", "")[:2000],
            important_facts_json=json.dumps(intel.get("important_facts", [])),
            timeline_json=json.dumps(intel.get("timeline", [])),
            related_developments_json=json.dumps(intel.get("related_developments", [])),
            source_comparison=intel.get("source_comparison", "")[:1500],
            confirmed_vs_unverified_json=json.dumps(intel.get("confirmed_vs_unverified", {"confirmed": [], "unverified": []})),
            category=primary.category,
            geo_tag=primary.geo_tag or "Worldwide",
            primary_source=primary.source,
            image_url=image_url,
            published_at=_ensure_utc(primary.publication_date),
            relevance_score=score,
        )
        db.session.add(cluster)
        db.session.flush()

        for art, sim in group:
            db.session.add(ClusterArticle(cluster_id=cluster.id, article_id=art.id, similarity_score=float(sim)))

        clusters.append(cluster)

    db.session.commit()
    return clusters


def serialize_cluster(cluster: StoryCluster, include_articles: bool = False) -> dict:
    links = ClusterArticle.query.filter_by(cluster_id=cluster.id).all()
    articles = [db.session.get(NewsArticle, link.article_id) for link in links]
    articles = [a for a in articles if a is not None]

    def _safe_json(raw, fallback):
        try:
            return json.loads(raw) if raw else fallback
        except Exception:
            return fallback

    data = {
        "id": cluster.id,
        "title": cluster.title,
        "summary": cluster.summary,
        "background": cluster.background,
        "important_facts": _safe_json(cluster.important_facts_json, []),
        "timeline": _safe_json(cluster.timeline_json, []),
        "related_developments": _safe_json(cluster.related_developments_json, []),
        "source_comparison": cluster.source_comparison,
        "confirmed_vs_unverified": _safe_json(
            cluster.confirmed_vs_unverified_json, {"confirmed": [], "unverified": []}
        ),
        "category": cluster.category,
        "geo_tag": cluster.geo_tag,
        "primary_source": cluster.primary_source,
        "source_count": len({a.source for a in articles}) or 1,
        "image_url": cluster.image_url,
        "published_at": cluster.published_at.isoformat() if cluster.published_at else None,
        "relevance_score": cluster.relevance_score,
        "sources": [
            {
                "id": a.id,
                "source": a.source,
                "headline": a.headline,
                "original_url": a.original_url,
                "publication_date": a.publication_date.isoformat() if a.publication_date else None,
                "author": a.author,
            }
            for a in articles
        ],
    }
    if include_articles:
        data["articles"] = [a.to_dict() for a in articles]
    return data

