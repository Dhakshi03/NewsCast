import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

IS_SERVERLESS = bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


def _resolve_database_url() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw:
        if raw.startswith("postgres://"):
            return raw.replace("postgres://", "postgresql://", 1)
        return raw
    if IS_SERVERLESS:
        return "sqlite:////tmp/newscast.db"
    return f"sqlite:///{(BASE_DIR / 'instance' / 'newscast.db').as_posix()}"


def _engine_options(url: str) -> dict:
    if not url.startswith("postgresql"):
        return {}
    if IS_SERVERLESS:
        # Each serverless instance is short-lived: don't hold pooled connections open on Neon.
        from sqlalchemy.pool import NullPool

        return {"poolclass": NullPool, "connect_args": {"connect_timeout": 10}}
    return {"pool_pre_ping": True, "pool_recycle": 280, "pool_size": 3, "max_overflow": 2}


def _resolve_audio_dir() -> Path:
    custom = os.getenv("AUDIO_CACHE_DIR", "").strip()
    if custom:
        return Path(custom)
    if IS_SERVERLESS:
        return Path("/tmp/audio_cache")
    return BASE_DIR / "audio_cache"


class Config:
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-newscast-secret-key-change-me")
    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    SQLALCHEMY_DATABASE_URI = _resolve_database_url()
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options(SQLALCHEMY_DATABASE_URI)
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Audio cache directory on server (short-term generation cache; client persists locally in OPFS/IndexedDB)
    AUDIO_CACHE_DIR = _resolve_audio_dir()

    # LLM configuration (never exposed to frontend)
    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
    LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
    LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite").strip()
    LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").strip()

    # Optional external News APIs (supplement built-in RSS feeds)
    NEWSAPI_KEY = os.getenv("NEWSAPI_KEY", "").strip()
    GNEWS_API_KEY = os.getenv("GNEWS_API_KEY", "").strip()

    # Default TTS Voice
    TTS_DEFAULT_VOICE = os.getenv("TTS_DEFAULT_VOICE", "en-US-AndrewNeural").strip()

    # Cookie/session settings
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = IS_SERVERLESS
