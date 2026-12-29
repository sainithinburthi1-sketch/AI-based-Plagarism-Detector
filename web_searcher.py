"""Bounded, opt-in external search. All fetched destinations are public HTTPS."""
import ipaddress
import json
import logging
import re
import socket
import threading
import time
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
    candidates = [s for s in split_into_sentences(text) if len(s.split()) >= 4]
    if not candidates:
        return []
    count = min(len(candidates), max_queries)
    picked = [candidates[int(i * len(candidates) / count)] for i in range(count)]
    queries = []
    for sentence in picked:
        words = re.findall(r"[\w\u0900-\u0963\u0c00-\u0c7f]+", sentence)[:12]
        if len(words) >= 4:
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




_search_slot = threading.Lock()
_next_search = 0.0


def search_mwmbl(query):
    """One anonymous public-index lookup per scan, at most one each second."""
    global _next_search
    stop = set("a an and as at are be by for from has have in is it of on or that the to was were which with".split())
    terms = query.strip('"').split()
    keywords = [w for w in terms if w.casefold() not in stop]
    # A short topic query improves recall. Compare the original text locally.
    phrase = " ".join((keywords if len(keywords) >= 2 else terms)[:4])
    url = "https://api.mwmbl.org/api/v2/search/?" + urlencode({"q":phrase})
    request = Request(url, headers={"User-Agent":API_USER_AGENT, "Accept":"application/json"})
    with _search_slot:
        now = time.monotonic()
        if now < _next_search:
            raise RuntimeError("Public search rate limit")
        _next_search = now + 1.01
    with urlopen(request, timeout=8) as response:
        if response.status != 200 or urlsplit(response.geturl()).hostname != "api.mwmbl.org":
            raise ValueError("Unexpected search response")
        data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("Search response too large")
    results = []
    for row in json.loads(data).get("results", []):
        link = row.get("url")
        if not _safe_result_url(link) or row.get("engine") == "wikipedia":
            continue
        results.append({"href":link, "title":row.get("title"), "body":row.get("content") or ""})
        if len(results) == 3:
            break
    return results


def search_general(query, backend, max_results=3):
    from ddgs import DDGS
    return list(DDGS(timeout=5).text(query, max_results=max_results, backend=backend))


def search_crossref(query, max_results=2):
    params = urlencode({"query.bibliographic": query.strip('"'), "rows": 5,
                        "select": "title,URL,abstract"})
    request = Request("https://api.crossref.org/works?" + params,
                      headers={"User-Agent": API_USER_AGENT, "Accept": "application/json"})
    with urlopen(request, timeout=6) as response:
        if response.status != 200 or urlsplit(response.geturl()).hostname != "api.crossref.org":
            raise ValueError("Unexpected Crossref response")
        data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("Crossref payload too large")
    docs = []
    for item in json.loads(data)["message"]["items"]:
        url = item.get("URL")
        title = (item.get("title") or [""])[0]
        if not title or not _safe_result_url(url) or urlsplit(url).hostname != "doi.org":
            continue
        abstract = BeautifulSoup(item.get("abstract") or "", "html.parser").get_text(" ", strip=True)
        if not abstract and len(title.split()) < 4:
            continue
        docs.append({"id":url, "url":url, "name":title[:250], "type":"web", "provider":"Crossref",
                     "text":(title + "\n\n" + abstract)[:MAX_PAGE_CHARS],
                     "coverage":"title_and_abstract" if abstract else "title_only"})
    return docs[:max_results]


def page_document(provider, url, item, query_text):
    content = fetch_webpage_content(url)
    snippet = str(item.get("body") or item.get("snippet") or "").strip()
    coverage = "page_excerpt"
    if not content or len(content.split()) < 20:
        content = snippet
        coverage = "search_snippet"
    elif snippet and snippet not in content:
        content = snippet + "\n\n" + content
        coverage = "page_excerpt_and_snippet"
    if content:
        # Limit long pages to a short, relevant excerpt to keep CPU usage bounded.
        if len(content) > 2300:
            words = set(re.findall(r"\w{4,}", query_text.casefold()))
            blocks = [content[i:i+2000] for i in range(0,len(content),1600)]
            content = max(blocks, key=lambda b:len(words.intersection(re.findall(r"\w{4,}",b.casefold()))))
            if snippet and snippet not in content:
                content = snippet + "\n\n" + content
        return {"id":url, "name":str(item.get("title") or urlsplit(url).hostname)[:250],
                "text":content[:MAX_PAGE_CHARS], "type":"web", "url":url,
                "coverage":coverage, "provider":provider}


def search_online_sources(query_text, max_queries=4, max_pages=6):
    queries = extract_search_queries(query_text, max_queries)
    candidates, errors = {}, {}
    successful = set()
    # Give each independent provider a bounded share of the source budget.
    # Only the selected phrases leave the server, never the entire file.
    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = {}
        for i, query in enumerate(queries):
            jobs = {}
            if i == 0:
                jobs["Mwmbl"] = (search_mwmbl, query)
            jobs["DuckDuckGo"] = (search_duckduckgo, query, 3)
            if i == 0:
                jobs.update({"Brave": (search_general, query, "brave"),
                             "Yahoo": (search_general, query, "yahoo"),
                             "Crossref": (search_crossref, query),
                             "Wikipedia": (search_wikipedia, query, 2)})
            elif i == 1:
                jobs["Yahoo"] = (search_general, query, "yahoo")
                jobs["Wikipedia"] = (search_wikipedia, query, 1)
            for provider, (fn, *args) in jobs.items():
                tasks[pool.submit(fn, *args)] = (provider, i)
        for future, (provider, i) in tasks.items():
            errors.setdefault(provider, 0)
            try:
                for item in future.result():
                    url = item.get("href") or item.get("url")
                    if _safe_result_url(url):
                        candidates.setdefault(provider, {}).setdefault(url, item)
                        successful.add(i)
            except Exception:
                errors[provider] += 1
        selected = {}
        groups = [list(group.items()) for group in candidates.values()]
        for rank in range(max_pages):
            for provider, group in zip(candidates, groups):
                if rank < len(group) and len(selected) < max_pages:
                    url, item = group[rank]
                    if url not in selected:
                        if provider in {"Wikipedia","Crossref"}:
                            selected[url] = item
                        else:
                            selected[url] = pool.submit(page_document, provider, url, item, query_text)
        docs = []
        for result in selected.values():
            try:
                doc = result if isinstance(result, dict) else result.result()
                if doc:
                    docs.append(doc)
            except Exception:
                continue
    providers = sorted({d["provider"] for d in docs})
    if not queries:
        note = "Use a sentence with at least four words for online checking."
    elif not docs:
        note = "No usable online sources were returned. Online originality cannot be assessed."
    else:
        note = "Compared " + ", ".join(providers) + ". Coverage is limited to the listed excerpts, snippets or titles."
    return docs, {"status":"limited" if docs else "unavailable", "queries":len(queries),
                  "query_failures":len(queries) - len(successful), "pages":len(docs),
                  "snippets":sum("snippet" in d["coverage"] for d in docs),
                  "providers":providers, "provider_errors":errors, "note":note}
