import socket
import pytest
import web_searcher as web


@pytest.mark.parametrize("url", ["http://example.com", "https://localhost:1234", "file:///etc/passwd", "https://u:p@example.com"])
def test_unsafe_url(url):
    with pytest.raises(ValueError):
        web.validate_https_url(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.3", "169.254.169.254", "::1"])
def test_reject_private_resolution(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a,**k: [(None,None,None,None,(address,443))])
    with pytest.raises(ValueError):
        web.validate_https_url("https://example.com/")


def test_public_resolution_is_pinned(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a,**k: [(None,None,None,None,("8.8.8.8",443))])
    assert web.validate_https_url("https://example.com/article?one=2") == ("example.com","8.8.8.8","/article?one=2")


def test_web_snippets_distinguished(monkeypatch):
    monkeypatch.setattr(web,"search_duckduckgo", lambda *a,**k: [{"href":"https://example.com/article","title":"Article","body":"Search result excerpt."}])
    monkeypatch.setattr(web,"fetch_webpage_content",lambda _: "")
    docs, status = web.search_online_sources("One long sentence that is used for a search query.")
    assert docs[0]["coverage"] == "search_snippet"
    assert status["snippets"] == 1 and status["status"] == "limited"


def test_search_failure_not_success(monkeypatch):
    def fail(*_,**__): raise RuntimeError()
    monkeypatch.setattr(web,"search_duckduckgo", fail)
    docs, status = web.search_online_sources("One long sentence that is used for a search query.")
    assert not docs and status["status"] == "unavailable"
