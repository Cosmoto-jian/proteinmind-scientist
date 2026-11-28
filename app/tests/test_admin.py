def test_admin_requires_token(client):
    assert client.get("/api/admin/submissions").status_code == 401
    assert client.get("/api/admin/chats").status_code == 401


def test_admin_json_and_csv(client, db):
    db.execute(
        "insert into submissions(created_at,name,email,consent,ip_hash) "
        "values('2026-01-01','Ada','a@example.com',1,'x')"
    )
    db.commit()
    h = {"Authorization": "Bearer test-admin"}
    j = client.get("/api/admin/submissions", headers=h)
    assert j.status_code == 200 and j.json()["items"][0]["name"] == "Ada"
    c = client.get("/api/admin/submissions?format=csv", headers=h)
    assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv")
    assert "Ada" in c.text

def test_csv_exports_untrusted_cells_as_text(client, db):
    import csv
    import io

    values = ("  =1+1", "+123", "-2+4", "@SUM(2)", "\t=1", "＝2")
    db.execute("insert into submissions(created_at,name,email,organization,role,interest,message,consent,ip_hash) "
               "values('2026-01-01',?,?,?,?,?,?,1,'ip')", values)
    db.commit()
    headers = {"Authorization": "Bearer test-admin"}
    response = client.get("/api/admin/submissions?format=csv", headers=headers)
    fields = ("name", "email", "organization", "role", "interest", "message")
    row = next(csv.DictReader(io.StringIO(response.text)))
    assert [row[f] for f in fields] == ["'" + value for value in values]
    original = client.get("/api/admin/submissions", headers=headers).json()["items"][0]
    assert tuple(original[f] for f in fields) == values
