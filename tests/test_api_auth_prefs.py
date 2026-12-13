def test_auth_lifecycle(client):
    # Unauthenticated check
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/preferences").status_code == 401

    # Register
    reg = client.post(
        "/api/auth/register",
        json={"name": "Aria", "email": "aria@example.com", "password": "secret123"},
    )
    assert reg.status_code == 201
    data = reg.get_json()
    assert data["user"]["email"] == "aria@example.com"
    assert "token" in data

    # Duplicate email rejected
    dup = client.post(
        "/api/auth/register",
        json={"name": "Aria", "email": "aria@example.com", "password": "secret123"},
    )
    assert dup.status_code == 409

    # Me works
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.get_json()["user"]["name"] == "Aria"

    # Logout & Login
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401

    login = client.post(
        "/api/auth/login",
        json={"email": "aria@example.com", "password": "secret123"},
    )
    assert login.status_code == 200


def test_preferences_update(auth_client):
    res = auth_client.get("/api/preferences")
    assert res.status_code == 200
    body = res.get_json()
    assert "Technology" in body["options"]["topics"]
    assert len(body["options"]["voices"]) >= 4

    upd = auth_client.put(
        "/api/preferences",
        json={
            "topics": ["Cybersecurity", "Artificial Intelligence", "India News"],
            "geo_coverage": {
                "cities": ["Bengaluru"],
                "states": ["Karnataka"],
                "countries": ["India"],
                "worldwide": True,
            },
            "podcast_duration_minutes": 10,
            "preferred_voice": "en-IN-NeerjaNeural",
            "narration_style": "Investigative",
            "news_freshness_hours": 72,
            "excluded_topics": ["celebrity gossip"],
            "complete_onboarding": True,
        },
    )
    assert upd.status_code == 200
    u_data = upd.get_json()
    assert u_data["preferences"]["podcast_duration_minutes"] == 10
    assert u_data["preferences"]["preferred_voice"] == "en-IN-NeerjaNeural"
    assert u_data["user"]["onboarding_completed"] is True



def test_token_survives_a_fresh_serverless_database(app, client):
    """A signed token must find (or rebuild) its own user, never a different user with the same id."""
    from backend.auth import generate_auth_token

    with app.app_context():
        token = generate_auth_token(1, "first@newscast.test", "First Person")

    # Simulate another instance whose database already has a *different* user with id 1.
    other = app.test_client()
    resp = other.post(
        "/api/auth/register",
        json={"name": "Someone Else", "email": "else@newscast.test", "password": "password123"},
    )
    assert resp.status_code == 201

    fresh = app.test_client()
    me = fresh.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.get_json()["user"]["email"] == "first@newscast.test"


def test_token_without_matching_row_is_rehydrated(app, client):
    from backend.auth import generate_auth_token

    with app.app_context():
        token = generate_auth_token(999, "ghost@newscast.test", "Ghost")
    resp = client.get("/api/preferences", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
