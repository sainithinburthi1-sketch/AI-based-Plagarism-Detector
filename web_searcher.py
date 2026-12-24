"""Bounded, opt-in external search. All fetched destinations are public HTTPS."""
import ipaddress
import json
import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import urllib3
from bs4 import BeautifulSoup

from plagiarism_engine import split_into_sentences

LOG = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 256 * 1024
MAX_PAGE_CHARS = 12_000
WIKIMEDIA_API = "https://en.wikipedia.org/w/api.php"
API_USER_AGENT = "VeriTextAI/2.1 (https://github.com/sainithinburthi1-sketch/AI-based-Plagarism-Detector)"


def extract_search_queries(text, max_queries=4):
    candidates = [s for s in split_into_sentences(text) if len(s.split()) >= 6]
    if not candidates:
        return []
    count = min(len(candidates), max_queries)
    picked = [candidates[int(i * len(candidates) / count)] for i in range(count)]
    queries = []
    for sentence in picked:
        words = re.findall(r"\w+", sentence)[:12]
        if len(words) >= 6:
            queries.append('"' + " ".join(words) + '"')
    return list(dict.fromkeys(queries))


def validate_https_url(url):
    """Resolve and reject nonpublic IPs; return pinned endpoint and canonical URL."""
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) <= 32 for c in url):
        raise ValueError("Invalid URL")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("Only public HTTPS on port 443 is allowed")
    host = parsed.hostname.encode("idna").decode("ascii")
    addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise ValueError("Nonpublic destination")
    # Connect to the validated IP, not a second DNS lookup. Certificate validation uses host.
    target = sorted(addresses)[0]
    path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return host, target, path


def fetch_webpage_content(url):
    for _ in range(3):
        pool = response = None
        try:
            host, ip, path = validate_https_url(url)
            pool = urllib3.HTTPSConnectionPool(ip, port=443, server_hostname=host,
                       assert_hostname=host, cert_reqs="CERT_REQUIRED", maxsize=1)
            response = pool.request("GET", path, headers={"Host": host, "User-Agent": "VeriTextAI/2.0",
                                    "Accept": "text/html", "Accept-Encoding": "identity"},
                                    timeout=urllib3.Timeout(connect=3, read=4, total=7),
                                    retries=False, redirect=False, preload_content=False)
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    return ""
                url = urljoin(url, location)
                continue  # Resolve and validate each redirect independently.
            content_type = response.headers.get("Content-Type", "").lower()
            if response.status != 200 or "text/html" not in content_type:
                return ""
            if response.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                return ""
            data = response.read(MAX_RESPONSE_BYTES + 1, decode_content=False)
            if len(data) > MAX_RESPONSE_BYTES:
                return ""
            soup = BeautifulSoup(data, "html.parser")
            for element in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
                element.decompose()
            main = soup.select_one("main, article") or soup
            return re.sub(r"\s+", " ", main.get_text(separator=" ")).strip()[:MAX_PAGE_CHARS]
        except (ValueError, OSError, urllib3.exceptions.HTTPError):
            return ""
        finally:
            if response is not None:
                response.close()
            if pool is not None:
                pool.close()
    return ""


def search_duckduckgo(query, max_results=3):
    from ddgs import DDGS
    return list(DDGS(timeout=5).text(query, max_results=max_results, backend="duckduckgo"))


def _safe_result_url(url):
    # UI links also only expose ordinary HTTPS URLs, never arbitrary schemes.
    try:
        if not isinstance(url, str) or len(url) > 2048 or any(ord(c) <= 32 for c in url):
            return False
        parsed = urlsplit(url)
        return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and parsed.port in (None, 443)
    except (TypeError, ValueError):
        return False


def _wikimedia_query(query, max_results):
    """Use Wikimedia's official public API, not scraped search-result pages."""
    params = {
        "action": "query", "generator": "search", "gsrsearch": query,
        "gsrlimit": max_results, "gsrnamespace": 0,
        "list": "search", "srsearch": query, "srlimit": max_results, "srnamespace": 0,
        "srprop": "snippet", "prop": "extracts|info", "exintro": 1,
        "explaintext": 1, "exchars": 1200, "exlimit": max_results, "inprop": "url",
        "format": "json", "formatversion": 2,
    }
    request = Request(WIKIMEDIA_API + "?" + urlencode(params), headers={
        "User-Agent": API_USER_AGENT, "Accept": "application/json",
    })
    with urlopen(request, timeout=10) as response:
        if response.status != 200 or urlsplit(response.geturl()).hostname != "en.wikipedia.org":
            raise ValueError("Wikimedia returned an unexpected response.")
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Wikimedia response exceeded the limit.")
    payload = json.loads(body)
    if payload.get("error"):
        raise ValueError("Wikimedia search request failed.")
    result = payload.get("query", {})
    snippets = {item.get("pageid"): BeautifulSoup(item.get("snippet", ""), "html.parser").get_text(" ", strip=True)
                for item in result.get("search", [])}
    pages = sorted(result.get("pages", []), key=lambda p: p.get("index", 999))
    documents = []
    for page in pages:
        url = page.get("fullurl", "")
        if not _safe_result_url(url) or urlsplit(url).hostname != "en.wikipedia.org":
            continue
        extract = str(page.get("extract") or "").strip()
        snippet = snippets.get(page.get("pageid"), "").strip()
        # Keep actual excerpts and snippets separate; never invent article text.
        if extract and snippet and snippet not in extract:
            body, coverage = extract + "\n\n" + snippet, "wikipedia_excerpt_and_snippet"
        elif extract:
            body, coverage = extract, "wikipedia_excerpt"
        elif snippet:
            body, coverage = snippet, "search_snippet"
        else:
            continue
        documents.append({"id": url, "name": str(page.get("title") or "Wikipedia")[:250],
                          "text": body[:MAX_PAGE_CHARS], "type": "web", "url": url,
                          "coverage": coverage, "provider": "Wikipedia"})
    return documents[:max_results]


def search_wikipedia(query, max_results=3):
    # Prefer exact phrase search. If Wikipedia has no exact phrase, search
    # the same already-approved words without quotes; results remain partial.
    docs = _wikimedia_query(query, max_results)
    if not docs and query.startswith('"') and query.endswith('"'):
        docs = _wikimedia_query(query[1:-1], max_results)
    return docs


def search_online_sources(query_text, max_queries=4, max_pages=6):
    queries = extract_search_queries(query_text, max_queries)
    found, fallback_docs = {}, {}
    failures, provider_errors = 0, {"DuckDuckGo": 0, "Wikipedia": 0}
    for query in queries:
        if len(found) + len(fallback_docs) >= max_pages:
            break
        try:
            items = search_duckduckgo(query, max_results=3)
        except Exception:
            provider_errors["DuckDuckGo"] += 1
            items = []
        valid_items = []
        for item in items:
            url = item.get("href") or item.get("url")
            if url and _safe_result_url(url):
                valid_items.append((url, item))
        if valid_items:
            for url, item in valid_items:
                if len(found) + len(fallback_docs) >= max_pages:
                    break
                found.setdefault(url, item)
            continue
        # DuckDuckGo may be unavailable on hosted servers; use a separate
        # documented public source provider rather than pretending to find matches.
        try:
            fallback = search_wikipedia(query, max_results=min(3, max_pages - len(found) - len(fallback_docs)))
        except Exception:
            provider_errors["Wikipedia"] += 1
            failures += 1
            fallback = []
        for doc in fallback:
            if doc["url"] not in found:
                fallback_docs.setdefault(doc["url"], doc)

    docs = list(fallback_docs.values())
    with ThreadPoolExecutor(max_workers=3) as executor:
        pending = {executor.submit(fetch_webpage_content, url): url for url in found}
        for future in as_completed(pending):
            url = pending[future]
            item = found[url]
            try:
                content = future.result()
            except Exception:
                content = ""
            coverage = "page_excerpt"
            if not content or len(content.split()) < 20:
                content = item.get("body") or item.get("snippet") or ""
                coverage = "search_snippet"
            if content:
                docs.append({"id": url, "name": str(item.get("title") or urlsplit(url).hostname)[:250],
                             "text": content[:MAX_PAGE_CHARS], "type": "web", "url": url,
                             "coverage": coverage, "provider": "DuckDuckGo"})
    # If search returned links but no readable page or snippet, still try
    # the official API once, subject to the same bounded query and result limits.
    if not docs and found and queries:
        try:
            docs = search_wikipedia(queries[0], max_results=min(3, max_pages))
        except Exception:
            provider_errors["Wikipedia"] += 1
            failures += 1
    docs = sorted(docs, key=lambda doc: doc["url"])[:max_pages]
    providers = sorted({doc["provider"] for doc in docs})
    if providers == ["Wikipedia"]:
        note = "General web search returned no usable sources; English Wikipedia API excerpts and snippets were checked instead. Coverage is limited to these sources."
    elif "Wikipedia" in providers:
        note = "Checked selected general web results and English Wikipedia API excerpts or snippets. Coverage is limited to the returned sources."
    elif docs:
        note = "Checked selected general web page excerpts or search snippets. Coverage does not include the entire internet."
    else:
        note = "No usable online sources were returned by the search providers; online originality cannot be assessed."
    return docs, {"status": "limited" if docs else "unavailable", "queries": len(queries),
                  "query_failures": failures, "pages": len(docs),
                  "snippets": sum("snippet" in d["coverage"] for d in docs),
                  "providers": providers, "provider_errors": provider_errors,
                  "note": note}
