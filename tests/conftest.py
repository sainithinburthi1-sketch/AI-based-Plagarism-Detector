import pytest

from app import create_app


@pytest.fixture
def app(tmp_path):
    application = create_app({"TESTING": True, "SECRET_KEY": "test-only-secret",
                              "SESSION_COOKIE_SECURE": False, "DATABASE_URL": f"sqlite:///{tmp_path / 'test.db'}",
                              "SEMANTIC_ENABLED": False, "ENABLE_WEB_SEARCH": True})
    yield application
    application.extensions["repository"].engine.dispose()


def signin(client, name="tester"):
    client.get("/register")
    with client.session_transaction() as sess:
        csrf = sess["csrf"]
    response = client.post("/register", data={"username": name, "password": "test-password-123", "csrf_token": csrf})
    assert response.status_code == 302
    with client.session_transaction() as sess:
        return {"X-CSRF-Token": sess["csrf"]}
