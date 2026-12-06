from flask import Blueprint, jsonify, request
from backend.auth import get_current_user, login_required
from backend.extensions import db
from backend.models import NewsArticle, StoryCluster
from backend.preferences import get_or_create_preference, serialize_preferences
from backend.services.news_collector import collect_news_for_preferences, search_live_sources_for_query
from backend.services.news_intelligence import cluster_and_rank_articles, serialize_cluster

news_bp = Blueprint("news", __name__, url_prefix="/api/news")


@news_bp.route("", methods=["GET"])
@login_required
def list_news():
    user = get_current_user()
    pref = get_or_create_preference(user.id)
    prefs = serialize_preferences(pref)

    category = (request.args.get("category") or "").strip()
    refresh = request.args.get("refresh") == "1"

    clusters_q = StoryCluster.query
    if category:
        clusters_q = clusters_q.filter(StoryCluster.category.ilike(category))

    clusters = clusters_q.order_by(StoryCluster.relevance_score.desc(), StoryCluster.published_at.desc()).limit(24).all()

    if refresh or not clusters:
        topics = [category] if category else (prefs.get("topics") or ["Technology", "World Affairs"])
        articles = collect_news_for_preferences(topics, prefs.get("geo_coverage"), max_per_feed=5)
        if not articles:
            articles = NewsArticle.query.order_by(NewsArticle.publication_date.desc()).limit(30).all()
        clusters = cluster_and_rank_articles(articles, prefs, max_clusters=16)

    return jsonify(
        {
            "stories": [serialize_cluster(c) for c in clusters],
            "count": len(clusters),
        }
    )


@news_bp.route("/refresh", methods=["POST"])
@login_required
def refresh_news():
    user = get_current_user()
    pref = get_or_create_preference(user.id)
    prefs = serialize_preferences(pref)

    articles = collect_news_for_preferences(prefs.get("topics") or [], prefs.get("geo_coverage"), max_per_feed=5)
    clusters = cluster_and_rank_articles(articles, prefs, max_clusters=18)
    return jsonify({"stories": [serialize_cluster(c) for c in clusters], "count": len(clusters)})


@news_bp.route("/search", methods=["GET"])
@login_required
def search_news():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"stories": [], "live_results": [], "count": 0})

    pattern = f"%{q}%"
    local_clusters = (
        StoryCluster.query.filter(
            (StoryCluster.title.ilike(pattern))
            | (StoryCluster.summary.ilike(pattern))
            | (StoryCluster.category.ilike(pattern))
        )
        .order_by(StoryCluster.published_at.desc())
        .limit(12)
        .all()
    )

    live_results = search_live_sources_for_query(q, limit=6)
    saved_live_articles = []
    for item in live_results:
        existing = NewsArticle.query.filter_by(original_url=item["original_url"]).first()
        if not existing:
            existing = NewsArticle(
                headline=item["headline"],
                description=item["description"],
                source=item["source"],
                original_url=item["original_url"],
                publication_date=item["publication_date"],
                author=item["author"],
                image_url=item["image_url"],
                category=item["category"],
                geo_tag=item["geo_tag"],
                content=item["content"],
            )
            db.session.add(existing)
        saved_live_articles.append(existing)
    db.session.commit()

    return jsonify(
        {
            "stories": [serialize_cluster(c) for c in local_clusters],
            "live_results": [a.to_dict() for a in saved_live_articles],
            "count": len(local_clusters) + len(saved_live_articles),
        }
    )


@news_bp.route("/<int:cluster_id>", methods=["GET"])
@login_required
def get_news_detail(cluster_id: int):
    cluster = db.session.get(StoryCluster, cluster_id)
    if not cluster:
        return jsonify({"error": "News story not found"}), 404
    return jsonify({"story": serialize_cluster(cluster, include_articles=True)})


@news_bp.route("/<int:cluster_id>/sources", methods=["GET"])
@login_required
def get_news_sources(cluster_id: int):
    cluster = db.session.get(StoryCluster, cluster_id)
    if not cluster:
        return jsonify({"error": "News story not found"}), 404
    data = serialize_cluster(cluster, include_articles=True)
    return jsonify(
        {
            "cluster_id": cluster.id,
            "title": data["title"],
            "source_comparison": data["source_comparison"],
            "confirmed_vs_unverified": data["confirmed_vs_unverified"],
            "sources": data["sources"],
        }
    )

