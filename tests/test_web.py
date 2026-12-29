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
    monkeypatch.setattr(web,"search_wikipedia", fail)
    docs, status = web.search_online_sources("One long sentence that is used for a search query.")
    assert not docs and status["status"] == "unavailable"

def test_wikipedia_fallback_and_provider_reporting(monkeypatch):
    def fail(*_, **__):
        raise RuntimeError("General web search unavailable")
    monkeypatch.setattr(web, "search_duckduckgo", fail)
    monkeypatch.setattr(web, "search_wikipedia", lambda *a, **k: [
        {"id": "wiki", "name": "Earth", "text": "Earth is the third planet from the Sun.",
         "url": "https://en.wikipedia.org/wiki/Earth", "type": "web",
         "coverage": "wikipedia_excerpt", "provider": "Wikipedia"}])
    docs, coverage = web.search_online_sources("Earth is the third planet from the Sun.")
    assert docs[0]["provider"] == "Wikipedia"
    assert coverage["status"] == "limited" and coverage["providers"] == ["Wikipedia"]
    assert coverage["provider_errors"]["DuckDuckGo"] == 1
    assert "Wikipedia" in coverage["note"] and "limited" in coverage["note"]


def test_wikipedia_relaxes_when_phrase_not_found(monkeypatch):
    monkeypatch.setattr(web, "search_wikipedia", real_wikipedia)
    calls = []
    def search(query, limit):
        calls.append(query)
        return [] if query.startswith('"') else [{"name": "Test"}]
    monkeypatch.setattr(web, "_wikimedia_query", search)
    assert web.search_wikipedia('"test phrase"') == [{"name": "Test"}]
    assert calls == ['"test phrase"', "test phrase"]


def test_wikimedia_response_is_labeled_and_restricted(monkeypatch):
    import json
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def geturl(self): return web.WIKIMEDIA_API
        def read(self, _):
            return json.dumps({"query": {
                "pages": [
                    {"pageid": 1, "title": "Earth", "fullurl": "https://en.wikipedia.org/wiki/Earth",
                     "extract": "Earth is the third planet from the Sun."},
                    {"pageid": 2, "title": "Not a Wikimedia page", "fullurl": "https://example.com/x",
                     "extract": "Ignore this."},
                ],
                "search": [{"pageid": 1, "snippet": "<span class='searchmatch'>Earth</span> has a moon."}]
            }}).encode()
    monkeypatch.setattr(web, "urlopen", lambda request, timeout: Response())
    docs = web._wikimedia_query('"Earth is the third planet"', 3)
    assert len(docs) == 1
    assert docs[0]["coverage"] == "wikipedia_excerpt_and_snippet"
    assert docs[0]["provider"] == "Wikipedia"
    assert "Earth has a moon." in docs[0]["text"] and "<span" not in docs[0]["text"]


real_wikipedia = web.search_wikipedia
real_mwmbl = web.search_mwmbl

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(web, "search_mwmbl", lambda *a, **k: [])
    monkeypatch.setattr(web, "search_general", lambda *a, **k: [])
    monkeypatch.setattr(web, "search_crossref", lambda *a, **k: [])
    monkeypatch.setattr(web, "search_wikipedia", lambda *a, **k: [])


def test_general_provider_recovers(monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr(web, "search_duckduckgo", fail)
    monkeypatch.setattr(web, "search_general", lambda q, name: [
        {"href":"https://example.org/test", "title":"Example", "body":"A sentence about rice."}])
    monkeypatch.setattr(web, "fetch_webpage_content", lambda u: "")
    docs, info = web.search_online_sources("A sentence about rice.")
    assert len(docs) == 1 and info["providers"] == ["Brave"]
    assert info["provider_errors"]["DuckDuckGo"] == 1 and info["snippets"] == 1


def test_free_web_index_is_used(monkeypatch):
    import json
    from unittest.mock import MagicMock
    response = MagicMock()
    response.status = 200
    response.geturl.return_value = "https://api.mwmbl.org/api/v2/search/"
    response.read.return_value = json.dumps({"results":[
        {"url":"https://example.com/page", "title":"A source", "content":"A child rides a bicycle."},
        {"url":"file:///unsafe", "title":"Not a page"}]}).encode()
    monkeypatch.setattr(web, "_next_search", 0)
    monkeypatch.setattr(web, "urlopen", lambda *a, **k: MagicMock(__enter__=lambda self:response))
    monkeypatch.setattr(web, "search_mwmbl", real_mwmbl)
    monkeypatch.setattr(web, "search_duckduckgo", lambda *a: [])
    monkeypatch.setattr(web, "fetch_webpage_content", lambda _: "")
    docs, info = web.search_online_sources("A child rides a bicycle.")
    assert len(docs)==1 and info["providers"]==["Mwmbl"]
    assert docs[0]["coverage"] == "search_snippet"
