from io import BytesIO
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
    assert b"verified" in c.post("/recovery", data=dict(csrf_token=csrf(c), code=code)).data
    reset = app.test_client()
    reset.get("/recovery")
    data = dict(csrf_token=csrf(reset), username="tester")
    reset.post("/recovery", data=data)
    assert len(messages) == 2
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
