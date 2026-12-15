from datetime import datetime, timezone
from backend.extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    onboarding_completed = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    preference = db.relationship("UserPreference", backref="user", uselist=False, cascade="all, delete-orphan")
    google_identity = db.relationship("GoogleIdentity", back_populates="user", uselist=False, cascade="all, delete-orphan")
    podcasts = db.relationship("Podcast", backref="user", lazy=True, cascade="all, delete-orphan")
    deep_dives = db.relationship("DeepDiveSession", backref="user", lazy=True, cascade="all, delete-orphan")
    conversations = db.relationship("AssistantConversation", backref="user", lazy=True, cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "onboarding_completed": self.onboarding_completed,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class GoogleIdentity(db.Model):
    __tablename__ = "google_identities"

    id = db.Column(db.Integer, primary_key=True)
    google_sub = db.Column(db.String(255), nullable=False, unique=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, unique=True)
    user = db.relationship("User", back_populates="google_identity")


class UserPreference(db.Model):
    __tablename__ = "user_preferences"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)
    topics_json = db.Column(db.Text, nullable=False, default='["Technology","Artificial Intelligence","World Affairs"]')
    geo_coverage_json = db.Column(db.Text, nullable=False, default='{"cities":[],"states":[],"countries":["Worldwide"],"worldwide":true}')
    podcast_duration_minutes = db.Column(db.Integer, nullable=False, default=5)
    preferred_voice = db.Column(db.String(80), nullable=False, default="en-US-AndrewNeural")
    preferred_language = db.Column(db.String(40), nullable=False, default="English")
    narration_style = db.Column(db.String(60), nullable=False, default="Conversational")
    news_freshness_hours = db.Column(db.Integer, nullable=False, default=48)
    excluded_topics_json = db.Column(db.Text, nullable=False, default="[]")
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class NewsArticle(db.Model):
    __tablename__ = "news_articles"

    id = db.Column(db.Integer, primary_key=True)
    headline = db.Column(db.String(500), nullable=False)
    description = db.Column(db.Text, default="")
    source = db.Column(db.String(160), nullable=False, default="Unknown")
    original_url = db.Column(db.String(1000), unique=True, nullable=False)
    publication_date = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    author = db.Column(db.String(200), default="")
    image_url = db.Column(db.String(1000), default="")
    category = db.Column(db.String(100), nullable=False, default="World Affairs", index=True)
    geo_tag = db.Column(db.String(120), default="Worldwide")
    content = db.Column(db.Text, default="")
    fetched_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    cluster_links = db.relationship("ClusterArticle", backref="article", lazy=True, cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "headline": self.headline,
            "description": self.description,
            "source": self.source,
            "original_url": self.original_url,
            "publication_date": self.publication_date.isoformat() if self.publication_date else None,
            "author": self.author,
            "image_url": self.image_url,
            "category": self.category,
            "geo_tag": self.geo_tag,
            "content": self.content,
        }


class StoryCluster(db.Model):
    __tablename__ = "story_clusters"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(500), nullable=False)
    summary = db.Column(db.Text, nullable=False, default="")
    background = db.Column(db.Text, default="")
    important_facts_json = db.Column(db.Text, default="[]")
    timeline_json = db.Column(db.Text, default="[]")
    related_developments_json = db.Column(db.Text, default="[]")
    source_comparison = db.Column(db.Text, default="")
    confirmed_vs_unverified_json = db.Column(db.Text, default='{"confirmed":[],"unverified":[]}')
    category = db.Column(db.String(100), nullable=False, default="World Affairs", index=True)
    geo_tag = db.Column(db.String(120), default="Worldwide")
    primary_source = db.Column(db.String(160), default="")
    image_url = db.Column(db.String(1000), default="")
    published_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    relevance_score = db.Column(db.Float, default=1.0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    article_links = db.relationship("ClusterArticle", backref="cluster", lazy=True, cascade="all, delete-orphan")


class ClusterArticle(db.Model):
    __tablename__ = "cluster_articles"

    id = db.Column(db.Integer, primary_key=True)
    cluster_id = db.Column(db.Integer, db.ForeignKey("story_clusters.id"), nullable=False, index=True)
    article_id = db.Column(db.Integer, db.ForeignKey("news_articles.id"), nullable=False, index=True)
    similarity_score = db.Column(db.Float, default=1.0, nullable=False)


class Podcast(db.Model):
    __tablename__ = "podcasts"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    title = db.Column(db.String(300), nullable=False)
    description = db.Column(db.Text, default="")
    podcast_type = db.Column(db.String(40), default="daily", nullable=False)  # daily | deep_dive
    status = db.Column(db.String(40), default="pending", nullable=False)  # pending | processing | completed | failed
    progress_stage = db.Column(db.String(120), default="Queued")
    progress_percent = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text, default="")
    requested_duration_minutes = db.Column(db.Integer, default=5)
    actual_duration_seconds = db.Column(db.Float, default=0.0)
    voice = db.Column(db.String(80), default="en-US-AndrewNeural")
    narration_style = db.Column(db.String(60), default="Conversational")
    topics_json = db.Column(db.Text, default="[]")
    script_text = db.Column(db.Text, default="")
    audio_filename = db.Column(db.String(300), default="")
    generation_fingerprint = db.Column(db.String(128), index=True, default="")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    segments = db.relationship("PodcastSegment", backref="podcast", lazy=True, order_by="PodcastSegment.segment_index", cascade="all, delete-orphan")
    sentences = db.relationship("TranscriptSentence", backref="podcast", lazy=True, order_by="TranscriptSentence.sentence_index", cascade="all, delete-orphan")


class UsageCounter(db.Model):
    """How many AI requests of one kind a user made on one (UTC) day, for daily limits."""

    __tablename__ = "usage_counters"
    __table_args__ = (db.UniqueConstraint("user_id", "day", "kind", name="uq_usage_user_day_kind"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    day = db.Column(db.Date, nullable=False)
    kind = db.Column(db.String(20), nullable=False)
    count = db.Column(db.Integer, nullable=False, default=0)


class PodcastAudio(db.Model):
    """The episode's MP3, kept in the database so every server instance can serve it
    (serverless instances each have their own temporary disk)."""

    __tablename__ = "podcast_audio"

    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id", ondelete="CASCADE"), primary_key=True)
    data = db.Column(db.LargeBinary, nullable=False)
    size_bytes = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class PodcastSegment(db.Model):
    __tablename__ = "podcast_segments"

    id = db.Column(db.Integer, primary_key=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=False, index=True)
    cluster_id = db.Column(db.Integer, db.ForeignKey("story_clusters.id"), nullable=True)
    segment_index = db.Column(db.Integer, nullable=False)
    segment_type = db.Column(db.String(40), default="story")  # intro | story | analysis | conclusion
    headline = db.Column(db.String(500), nullable=False)
    short_summary = db.Column(db.Text, default="")
    category = db.Column(db.String(100), default="News")
    source = db.Column(db.String(160), default="Newscast")
    published_at = db.Column(db.String(80), default="")
    image_url = db.Column(db.String(1000), default="")
    original_url = db.Column(db.String(1000), default="")
    script_text = db.Column(db.Text, default="")
    start_time = db.Column(db.Float, default=0.0, nullable=False)
    end_time = db.Column(db.Float, default=0.0, nullable=False)


class TranscriptSentence(db.Model):
    __tablename__ = "transcript_sentences"

    id = db.Column(db.Integer, primary_key=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=False, index=True)
    segment_id = db.Column(db.Integer, db.ForeignKey("podcast_segments.id"), nullable=True)
    sentence_index = db.Column(db.Integer, nullable=False)
    text = db.Column(db.Text, nullable=False)
    start_time = db.Column(db.Float, default=0.0, nullable=False)
    end_time = db.Column(db.Float, default=0.0, nullable=False)
    word_timings_json = db.Column(db.Text, default="[]")


class ListeningHistory(db.Model):
    __tablename__ = "listening_history"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=False, index=True)
    position_seconds = db.Column(db.Float, default=0.0, nullable=False)
    playback_speed = db.Column(db.Float, default=1.0, nullable=False)
    completed = db.Column(db.Boolean, default=False, nullable=False)
    last_played_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class DeepDiveSession(db.Model):
    __tablename__ = "deep_dive_sessions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    cluster_id = db.Column(db.Integer, db.ForeignKey("story_clusters.id"), nullable=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=True)
    title = db.Column(db.String(500), nullable=False)
    user_query = db.Column(db.Text, nullable=False, default="")
    depth_level = db.Column(db.String(40), default="enthusiast", nullable=False)  # beginner | enthusiast | expert
    recommended_format = db.Column(db.String(20), default="article")  # article | podcast | both
    research_context_json = db.Column(db.Text, default="{}")
    sources_json = db.Column(db.Text, default="[]")
    timeline_json = db.Column(db.Text, default="[]")
    source_comparison = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    articles = db.relationship("DeepDiveArticle", backref="session", lazy=True, cascade="all, delete-orphan")
    podcasts = db.relationship("DeepDivePodcast", backref="session", lazy=True, cascade="all, delete-orphan")


class DeepDiveArticle(db.Model):
    __tablename__ = "deep_dive_articles"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("deep_dive_sessions.id"), nullable=False, index=True)
    headline = db.Column(db.String(500), nullable=False)
    content_markdown = db.Column(db.Text, nullable=False)
    sections_json = db.Column(db.Text, default="{}")
    sources_json = db.Column(db.Text, default="[]")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class DeepDivePodcast(db.Model):
    __tablename__ = "deep_dive_podcasts"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("deep_dive_sessions.id"), nullable=False, index=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=False)
    duration_minutes = db.Column(db.Integer, default=10)
    voice = db.Column(db.String(80), default="en-US-AndrewNeural")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class AssistantConversation(db.Model):
    __tablename__ = "assistant_conversations"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    podcast_id = db.Column(db.Integer, db.ForeignKey("podcasts.id"), nullable=True)
    deep_dive_id = db.Column(db.Integer, db.ForeignKey("deep_dive_sessions.id"), nullable=True)
    title = db.Column(db.String(300), default="Listening Assistant")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    messages = db.relationship("AssistantMessage", backref="conversation", lazy=True, order_by="AssistantMessage.created_at", cascade="all, delete-orphan")


class AssistantMessage(db.Model):
    __tablename__ = "assistant_messages"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("assistant_conversations.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)  # user | assistant
    content = db.Column(db.Text, nullable=False)
    context_segment_id = db.Column(db.Integer, nullable=True)
    sources_json = db.Column(db.Text, default="[]")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)



# Postgres enforces String(n) limits (SQLite silently ignores them). Long feed URLs or headlines
# must never crash an insert, so trim every length-limited text column before it is written.
from sqlalchemy import String as _String, event as _event  # noqa: E402


def _trim_to_column_limits(mapper, connection, target):
    for col in mapper.columns:
        limit = getattr(col.type, "length", None)
        if isinstance(col.type, _String) and limit:
            val = getattr(target, col.key, None)
            if isinstance(val, str) and len(val) > limit:
                setattr(target, col.key, val[:limit])


_event.listen(db.Model, "before_insert", _trim_to_column_limits, propagate=True)
_event.listen(db.Model, "before_update", _trim_to_column_limits, propagate=True)
