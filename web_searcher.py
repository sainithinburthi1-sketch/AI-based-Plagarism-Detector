"""Bounded, opt-in external search. All fetched destinations are public HTTPS."""
import ipaddress
import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlsplit, urlunsplit

import urllib3
from bs4 import BeautifulSoup

from plagiarism_engine import split_into_sentences

LOG = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 256 * 1024
MAX_PAGE_CHARS = 12_000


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


def search_online_sources(query_text, max_queries=4, max_pages=6):
    queries = extract_search_queries(query_text, max_queries)
    found, failures = {}, 0
    for query in queries:
        try:
            items = search_duckduckgo(query, max_results=3)
        except Exception:
            failures += 1
            continue
        for item in items:
            url = item.get("href") or item.get("url")
            if url and _safe_result_url(url):
                found.setdefault(url, item)
                if len(found) >= max_pages:
                    break
        if len(found) >= max_pages:
            break
    docs = []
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
                docs.append({"id": url, "name": str(item.get("title") or urlsplit(url).hostname)[:250], "text": content[:MAX_PAGE_CHARS],
                             "type": "web", "url": url, "coverage": coverage})
    docs.sort(key=lambda doc: doc["url"])
    return docs, {"status": "limited" if docs else "unavailable", "queries": len(queries),
                  "query_failures": failures, "pages": len(docs),
                  "snippets": sum(d["coverage"] == "search_snippet" for d in docs),
                  "note": "Web search covers selected phrases and page excerpts, not the entire internet."}
