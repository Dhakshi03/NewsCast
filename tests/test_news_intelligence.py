from datetime import datetime, timezone
from backend.extensions import db
from backend.models import NewsArticle
from backend.services.news_intelligence import cluster_and_rank_articles, serialize_cluster


def test_clustering_deduplication_and_filtering(app):
    with app.app_context():
        now = datetime.now(timezone.utc)
        articles = [
            NewsArticle(
                headline="Major Cloud Provider Patches Critical Zero-Day Vulnerability in Edge Routers",
                description="Security teams urged enterprises to apply firmware updates after active exploitation of an edge router zero-day.",
                source="BleepingComputer",
                original_url="https://example.com/sec-1",
                publication_date=now,
                category="Cybersecurity",
                geo_tag="Worldwide",
            ),
            NewsArticle(
                headline="Critical Zero-Day Vulnerability in Edge Routers Patched by Major Cloud Provider",
                description="Enterprises advised to patch edge router firmware immediately following reports of zero-day exploitation.",
                source="The Hacker News",
                original_url="https://example.com/sec-2",
                publication_date=now,
                category="Cybersecurity",
                geo_tag="Worldwide",
            ),
            NewsArticle(
                headline="Open-Source AI Benchmark Evaluates Reasoning Efficiency Across Small Models",
                description="Researchers published a standardized evaluation comparing reasoning efficiency in compact language models.",
                source="VentureBeat AI",
                original_url="https://example.com/ai-1",
                publication_date=now,
                category="Artificial Intelligence",
                geo_tag="Worldwide",
            ),
            NewsArticle(
                headline="Celebrity Gossip Weekend Box Office Roundup",
                description="Celebrity red carpet updates and box office figures.",
                source="Tabloid",
                original_url="https://example.com/ent-1",
                publication_date=now,
                category="Entertainment",
                geo_tag="Worldwide",
            ),
        ]
        for a in articles:
            db.session.add(a)
        db.session.commit()

        prefs = {
            "topics": ["Cybersecurity", "Artificial Intelligence"],
            "excluded_topics": ["celebrity gossip"],
            "news_freshness_hours": 48,
            "geo_coverage": {"cities": [], "states": [], "countries": [], "worldwide": True},
        }
        clusters = cluster_and_rank_articles(articles, prefs, similarity_threshold=0.25)

        # Should consolidate the two cybersecurity articles into 1 cluster + 1 AI cluster = 2 clusters, excluding Entertainment
        assert len(clusters) == 2
        serialized = [serialize_cluster(c, include_articles=True) for c in clusters]
        sec_cluster = next(c for c in serialized if c["category"] == "Cybersecurity")
        assert sec_cluster["source_count"] == 2
        assert len(sec_cluster["sources"]) == 2
        assert "BleepingComputer" in sec_cluster["source_comparison"]

