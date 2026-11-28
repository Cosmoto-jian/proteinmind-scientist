from app.security import generate_access_code, hash_access_code, verify_access_code


def test_hash_verify_roundtrip():
    salt = "00" * 16
    code = generate_access_code()
    h = hash_access_code(code, salt)
    assert len(h) == 64
    assert verify_access_code(code, salt, h) is True
    assert verify_access_code(code + "x", salt, h) is False


def test_unlock(client, settings):
    code = "correct-horse-12"
    salt = "11" * 16
    settings.access_code_salt = salt
    settings.access_code_hash = hash_access_code(code, salt)
    assert (
        client.post("/api/chat/unlock", headers={"X-Access-Code": code}).status_code
        == 200
    )
    assert (
        client.post("/api/chat/unlock", headers={"X-Access-Code": "nope"}).status_code
        == 401
    )


def test_unlock_wrong_attempts_rate_limited(client, settings):
    salt = "22" * 16
    settings.access_code_salt = salt
    settings.access_code_hash = hash_access_code("right-code", salt)
    for _ in range(5):
        assert (
            client.post(
                "/api/chat/unlock", headers={"X-Access-Code": "wrong"}
            ).status_code
            == 401
        )
    assert (
        client.post("/api/chat/unlock", headers={"X-Access-Code": "wrong"}).status_code
        == 429
    )
    assert (
        client.post(
            "/api/chat/unlock", headers={"X-Access-Code": "right-code"}
        ).status_code
        == 429
    )

def test_bad_codes_share_limit_across_chat_routes(client, settings):
    settings.access_code_hash = hash_access_code("valid", settings.access_code_salt)
    for _ in range(3):
        assert client.get("/api/chat/history", headers={"X-Access-Code": "bad"}).status_code == 401
    for route, payload in (("stream", {"message": "x"}), ("cancel", {"session_id": "s"})):
        assert client.post("/api/chat/"+route, headers={"X-Access-Code":"bad"}, json=payload).status_code == 401
    assert client.post("/api/chat/unlock", headers={"X-Access-Code":"valid"}).status_code == 429
