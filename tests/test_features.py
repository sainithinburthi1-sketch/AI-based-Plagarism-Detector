from io import BytesIO
import re
import shutil

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select

from conftest import signin
from repository_manager import users
from document_parser import extract_text_from_file


def csrf(client):
    with client.session_transaction() as state:
        return state["csrf"]


def test_verified_reset_and_session_revocation(app, monkeypatch):
    app.config["MAIL_ENABLED"] = True
    messages = []
    monkeypatch.setattr("accounts.deliver", lambda *args: messages.append(args))
    c = app.test_client()
    signin(c)
    c.post("/recovery", data=dict(csrf_token=csrf(c), email="user@example.org", password="test-password-123"))
    code = messages[-1][2]
    assert re.fullmatch(r"[0-9]{6}", code)
    assert b"verified" in c.post("/recovery", data=dict(csrf_token=csrf(c), code=code)).data
    reset = app.test_client()
    reset.get("/recovery")
    data = dict(csrf_token=csrf(reset), username="tester")
    reset.post("/recovery", data=data)
    assert len(messages) == 2
    assert re.fullmatch(r"[0-9]{6}", messages[-1][2])
    data.update(code=messages[-1][2], password="new-example-password")
    assert reset.post("/recovery", data=data).status_code == 302
    assert c.get("/api/history").status_code == 401
    reset.get("/login")
    data["csrf_token"] = csrf(reset)
    assert b"invalid or expired" in reset.post("/recovery", data=data).data
    assert reset.post("/login", data=data).status_code == 302


def test_admin_permissions(app):
    admin, member = app.test_client(), app.test_client()
    signin(admin, "owner")
    signin(member, "member")
    with app.extensions["repository"].engine.connect() as conn:
        ids = dict(conn.execute(select(users.c.username, users.c.id)).all())
    app.config["ADMIN_USER_ID"] = ids["owner"]
    assert member.get("/admin").status_code == 403
    assert b"member" in admin.get("/admin").data
    admin.post("/admin", data=dict(csrf_token=csrf(admin), uid=ids["member"], disabled="1"))
    assert member.get("/api/history").status_code == 401


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Local OCR binary required")
def test_real_image_and_scanned_pdf():
    image = Image.new("RGB", (720, 180), "white")
    ImageDraw.Draw(image).text((25, 50), "Library reference", fill="black", font_size=54)
    for fmt in ("PNG", "PDF", "JPEG"):
        buf = BytesIO()
        image.save(buf, format=fmt)
        assert "reference" in extract_text_from_file(buf, "scan."+fmt.lower()).lower()


def test_ocr_pixel_limit(monkeypatch):
    import ocr
    monkeypatch.setattr(ocr, "PIXELS", 100)
    buf = BytesIO()
    Image.new("RGB", (11, 11)).save(buf, "PNG")
    with pytest.raises(ValueError, match="megapixels"):
        extract_text_from_file(buf, "scan.png")


def test_owner_requires_verified_address(app, monkeypatch):
    app.config.update(MAIL_ENABLED=True, ADMIN_VERIFIED_EMAIL="owner@example.org")
    messages = []
    monkeypatch.setattr("accounts.deliver", lambda *args: messages.append(args))
    c = app.test_client()
    signin(c, "owner")
    assert c.get("/admin").status_code == 403
    c.post("/recovery", data=dict(csrf_token=csrf(c), email="owner@example.org", password="test-password-123"))
    assert c.get("/admin").status_code == 403
    c.post("/recovery", data=dict(csrf_token=csrf(c), code=messages[0][2]))
    assert c.get("/admin").status_code == 200


def test_resend_https(monkeypatch):
    import accounts
    from types import SimpleNamespace
    monkeypatch.setenv("RESEND_API_KEY", "dummy")
    monkeypatch.setenv("RESEND_FROM", "sender@example.org")
    def accept(pool, method, path, **opts):
        assert pool.host == "api.resend.com" and path == "/emails" and method == "POST"
        assert opts["headers"]["Authorization"] == "Bearer dummy"
        assert not opts["redirect"] and b"recipient@example.org" in opts["body"]
        return SimpleNamespace(status=200, data=b'{"id":"example"}')
    monkeypatch.setattr(accounts.urllib3.HTTPSConnectionPool, "request", accept)
    accounts.deliver("recipient@example.org","test","example","reset your password")


def test_saved_recovery_code(app):
    from bs4 import BeautifulSoup
    app.config.update(MAIL_ENABLED=False)
    c = app.test_client()
    signin(c)
    response = c.post("/recovery", data=dict(csrf_token=csrf(c),password="test-password-123"))
    code = BeautifulSoup(response.data, "html.parser").find(id="backup-code").text
    assert re.fullmatch(r"[0-9]{6}", code)
    c.post("/logout",data=dict(csrf_token=csrf(c)))
    c.get("/recovery")
    payload = dict(csrf_token=csrf(c),username="tester",password="new-test-password",code=code)
    assert c.post("/recovery",data=payload).status_code == 302
    c.get("/recovery")
    payload["csrf_token"] = csrf(c)
    assert b"invalid or expired" in c.post("/recovery",data=payload).data
    assert c.post("/login",data=payload).status_code == 302
    assert c.get("/admin").status_code == 403

def test_six_digit_recovery(app, monkeypatch):
    app.config["MAIL_ENABLED"] = True
    messages = []
    monkeypatch.setattr("accounts.deliver", lambda *args: messages.append(args))
    client = app.test_client()
    signin(client)
    numbers = iter([42, 0])
    monkeypatch.setattr("accounts.secrets.randbelow", lambda limit: next(numbers))
    request_code = dict(csrf_token=csrf(client), email="tester@example.org", password="test-password-123")
    page = client.post("/recovery", data=request_code)
    assert b'pattern="[0-9]{6}"' in page.data
    assert messages[-1][2] == "000042"

    def submit(code):
        return client.post("/recovery", data=dict(csrf_token=csrf(client), code=code))

    for invalid in ("", "12345", "1234567", "12a345", "１２３４５６", " 000042", "000042 "):
        assert submit(invalid).status_code == 400
    assert len(messages) == 1
    for _ in range(5):
        assert b"invalid or expired" in submit("111111").data
    assert b"invalid or expired" in submit("000042").data
    client.post("/recovery", data=request_code)
    assert messages[-1][2] == "000000"
    assert b"invalid or expired" in submit("000042").data
    assert b"verified" in submit("000000").data
