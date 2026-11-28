def valid(**kw):
    base = {
        "name": "Ada",
        "email": "ada@example.com",
        "consent": True,
        "organization": "Lab",
        "role": "PI",
        "interest": "dynamics",
        "message": "hello",
        "website": "",
    }
    base.update(kw)
    return base


def test_submission_stored(client, db):
    r = client.post(
        "/api/submissions", json=valid(), headers={"X-Real-IP": "203.0.113.9"}
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    row = db.execute("select name,email,consent,ip_hash from submissions").fetchone()
    assert row["name"] == "Ada" and row["consent"] == 1
    assert row["ip_hash"] != "203.0.113.9" and len(row["ip_hash"]) == 64


def test_missing_required(client):
    r = client.post("/api/submissions", json={"name": "Ada"})
    assert r.status_code == 422


def test_honeypot_drops_silently(client, db):
    r = client.post("/api/submissions", json=valid(website="bot"))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert db.execute("select count(*) from submissions").fetchone()[0] == 0


def test_rate_limit(client, db):
    for _ in range(3):
        assert client.post("/api/submissions", json=valid()).status_code == 200
    assert client.post("/api/submissions", json=valid()).status_code == 429


def test_cross_origin_rejected(client):
    r = client.post(
        "/api/submissions", json=valid(), headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403

def test_requires_affirmative_consent_and_nonblank_name(client, db):
    for payload in (valid(consent=False), valid(name="   ")):
        assert client.post("/api/submissions", json=payload).status_code == 422
    assert db.execute("select count(*) from submissions").fetchone()[0] == 0
