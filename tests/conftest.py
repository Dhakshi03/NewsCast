import pytest
from sqlalchemy import event
from app import create_app
from backend.extensions import db


@pytest.fixture
def app(tmp_path):
    db_path = tmp_path / "test_newscast.db"
    audio_dir = tmp_path / "audio_cache"
    application = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path.as_posix()}",
            "AUDIO_CACHE_DIR": audio_dir,
            "SECRET_KEY": "test-secret",
        }
    )
    with application.app_context():
        # Enforce foreign keys like Postgres does in production (SQLite ignores them by default).
        @event.listens_for(db.engine, "connect")
        def _fk_on(dbapi_conn, _):
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        db.engine.dispose()
        db.create_all()
    yield application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def auth_client(client):
    resp = client.post(
        "/api/auth/register",
        json={
            "name": "Test Listener",
            "email": "listener@newscast.test",
            "password": "password123",
        },
    )
    assert resp.status_code == 201
    return client

