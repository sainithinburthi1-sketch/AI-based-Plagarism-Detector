from io import BytesIO

from conftest import signin


def scan(client, headers, text="A private test sentence.", **kwargs):
    return client.post("/api/check", headers=headers, json={"text": text, "check_local": True, "check_web": False, **kwargs})


def test_auth_and_csrf(app):
    client = app.test_client()
    assert client.get("/").status_code == 302
    assert client.get("/api/history").status_code == 401
    assert client.post("/register", data={"username": "tester", "password": "test-password-123"}).status_code == 403
    headers = signin(client)
    assert client.get("/").status_code == 200
    assert client.delete("/api/history").status_code == 403
    assert client.delete("/api/history", headers=headers).status_code == 200


def test_register_demo_samples(app):
    client = app.test_client()
    signin(client)
    data = client.get("/api/repository").get_json()
    assert data["stats"]["total_files"] == 2
    assert all("text" not in f for f in data["files"])


def test_upload_scan_report_and_history(app):
    client = app.test_client()
    headers = signin(client)
    payload = {"file": (BytesIO(b"An original private reference sentence."), "source.txt")}
    uploaded = client.post("/api/repository/upload", data=payload, headers=headers)
    assert uploaded.status_code == 201
    response = scan(client, headers, "An original private reference sentence.")
    assert response.status_code == 200
    r = response.get_json()
    assert r["overall_score"] == 100 and r["exact_count"] == 1
    scan_id = r["scan_id"]
    assert client.get("/api/history").get_json()[0]["scan_id"] == scan_id
    html = client.get(f"/api/scans/{scan_id}/report/html")
    assert html.status_code == 200 and b"An original private reference sentence." in html.data
    pdf = client.get(f"/api/scans/{scan_id}/report/pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    # Client-supplied metrics cannot alter stored report.
    exported = client.post("/api/export-report", json={"scan_id": scan_id,"overall_score":0}, headers=headers)
    assert b"100.0%" in exported.data
    client.delete("/api/history", headers=headers)
    assert client.get(f"/api/scans/{scan_id}").status_code == 404


def test_user_isolation(app):
    alice, bob = app.test_client(), app.test_client()
    a, b = signin(alice, "alice"), signin(bob, "bob")
    uploaded = alice.post("/api/repository/upload", data={"file": (BytesIO(b"A confidential sentence."), "confidential.txt")}, headers=a).get_json()
    doc_id = uploaded["document"]["id"]
    assert bob.delete(f"/api/repository/{doc_id}", headers=b).status_code == 404
    assert all(row["id"] != doc_id for row in bob.get("/api/repository").get_json()["files"])
    result = scan(alice, a).get_json()
    assert bob.get(f"/api/scans/{result['scan_id']}").status_code == 404
    assert bob.get(f"/api/scans/{result['scan_id']}/report/pdf").status_code == 404
    bob.delete("/api/history", headers=b)
    assert len(alice.get("/api/history").get_json()) == 1


def test_invalid_requests(app):
    c = app.test_client()
    h = signin(c)
    for payload in ({"text": []},{"text":" "},{"text":"valid","check_web":"maybe"},
                    {"text":"valid","exact_threshold":"NaN"},{"text":"valid","exact_threshold":50,"paraphrase_threshold":70},
                    {"text":"valid","check_local":False,"check_web":False}):
        assert c.post("/api/check", headers=h, json=payload).status_code == 400
    assert c.post("/api/check", headers=h, data={"file": (BytesIO(b"not office"),"old.doc")}).status_code == 400
    assert c.post("/api/repository/upload", headers=h, data={"file": (BytesIO(b"fake"),"fake.pdf")}).status_code == 400
    assert c.post("/api/check", headers=h, data={"file": (BytesIO(b"exe"),"program.exe")}).status_code == 400


def test_web_failure_explicit(app, monkeypatch):
    import app as app_module
    c = app.test_client()
    h = signin(c)
    def fail(_):
        raise RuntimeError("Unavailable")
    monkeypatch.setattr(app_module, "search_online_sources", fail)
    data = scan(c, h, check_local=False, check_web=True).get_json()
    assert data["analysis_status"] == "insufficient_sources"
    assert data["web_coverage"]["status"] == "unavailable"
    assert data["overall_score"] is None


def test_web_off_by_default(app, monkeypatch):
    import app as app_module
    c = app.test_client()
    h = signin(c)
    def no_call(_):
        raise AssertionError("Unexpected external request")
    monkeypatch.setattr(app_module, "search_online_sources", no_call)
    data = c.post("/api/check", headers=h, json={"text":"Check local document."}).get_json()
    assert data["web_coverage"]["status"] == "disabled"


def test_logout(app):
    c = app.test_client()
    signin(c)
    with c.session_transaction() as sess:
        csrf = sess["csrf"]
    assert c.post("/logout", data={"csrf_token":csrf}).status_code == 302
    assert c.get("/api/repository").status_code == 401


def test_login_works(app):
    c = app.test_client()
    signin(c)
    with c.session_transaction() as sess:
        csrf = sess["csrf"]
    c.post("/logout", data={"csrf_token":csrf})
    c.get("/login")
    with c.session_transaction() as sess:
        csrf = sess["csrf"]
    assert c.post("/login",data={"username":"tester","password":"wrong","csrf_token":csrf}).status_code == 401
    assert c.post("/login",data={"username":"tester","password":"test-password-123","csrf_token":csrf}).status_code == 302
