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

