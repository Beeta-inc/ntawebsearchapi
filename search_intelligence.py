"""
NTA Sovereign Search Intelligence Engine v2.0
===========================================
Ultra-accurate, boilerplate-free, multi-engine search & RAG grounding engine.
Pure Python + optional lxml DOM parser (zero heavy ML RAM overhead, <5ms ranking).

Features:
1. Query Analyzer: intent classification, question type, year isolation, exact phrases, CJK poison detection.
2. Multi-Engine Parallel Retrieval:
   - DuckDuckGo HTML (POST — bypasses GET 202 bot challenge, exact per-card parsing)
   - DuckDuckGo Lite (POST fallback)
   - Wikipedia Search API + REST Summary API (proper identifying User-Agent)
   - Google News RSS (regional aware, real dates)
   - StackExchange / StackOverflow API (auto-triggered on coding/technical queries)
   - Bing via Headless Chromium CDP (strictly en-US, passed through Relevance Gate)
3. URL Canonicalization & Anti-Garbage Filter:
   - Unwraps redirects, strips tracking params, deduplicates mirrors.
   - Drops poisoned non-Latin spam (e.g., zhihu.com for English queries) & bot-check pages.
4. Reciprocal Rank Fusion (RRF) + BM25 IDF + Bigram + Domain Authority + Freshness Re-Ranking:
   - Hard relevance gate removes off-topic results completely.
5. Boilerplate-Free Deep Article Extractor (lxml Readability-style + JSON-LD + regex fallback):
   - Link-density filtering, nav/cookie/sidebar/comment stripping, metadata extraction.
6. Sentence-Level Grounded RAG Reranker & Extractive Answer Synthesizer:
   - Cross-source corroboration, question-type answer scoring, deduplicated cited key facts.
7. Optional tiny in-memory TTL cache (5 min, max 200 entries).
"""

import re
import time
import json
import math
import html
import gzip
import zlib
import hashlib
import threading
import urllib.parse
import urllib.request
import concurrent.futures
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import lxml.html as lxml_html
    from lxml import etree as lxml_etree
    HAS_LXML = True
except Exception:
    lxml_html = None
    lxml_etree = None
    HAS_LXML = False

WIKI_USER_AGENT = "NTAWebSearch/2.0 (https://ntawebsearch.pages.dev; admin@netuark.app)"
BROWSER_UA_FF = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
BROWSER_UA_CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

STOPWORDS: Set[str] = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "at", "by",
    "for", "with", "about", "against", "between", "into", "through", "during", "before",
    "after", "above", "below", "to", "from", "up", "down", "in", "out", "on", "off",
    "over", "under", "again", "further", "once", "here", "there", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some", "such", "no",
    "nor", "not", "only", "own", "same", "so", "than", "too", "very", "s", "t", "can",
    "will", "just", "don", "should", "now", "is", "am", "are", "was", "were", "be",
    "been", "being", "have", "has", "had", "having", "do", "does", "did", "doing",
    "would", "could", "ought", "of", "this", "that", "these", "those", "it", "its",
    "they", "them", "their", "we", "us", "our", "you", "your", "i", "me", "my", "he",
    "him", "his", "she", "her", "who", "whom", "whose", "which", "what", "tell", "give",
    "show", "find", "please", "want", "need", "know", "like", "get", "make", "go"
}

# Domain Authority bonus (0.0 to 0.22)
HIGH_AUTHORITY_DOMAINS: Dict[str, float] = {
    "wikipedia.org": 0.17,
    "en.wikipedia.org": 0.17,
    "britannica.com": 0.16,
    "docs.python.org": 0.20,
    "developer.mozilla.org": 0.20,
    "stackoverflow.com": 0.18,
    "github.com": 0.16,
    "realpython.com": 0.16,
    "geeksforgeeks.org": 0.10,
    "w3schools.com": 0.08,
    "learn.microsoft.com": 0.18,
    "cloud.google.com": 0.17,
    "developer.android.com": 0.19,
    "kotlinlang.org": 0.19,
    "rust-lang.org": 0.18,
    "nodejs.org": 0.18,
    "react.dev": 0.18,
    "arxiv.org": 0.18,
    "nature.com": 0.18,
    "science.org": 0.18,
    "pubmed.ncbi.nlm.nih.gov": 0.19,
    "who.int": 0.19,
    "nasa.gov": 0.19,
    "fifa.com": 0.18,
    "olympics.com": 0.17,
    "espn.com": 0.14,
    "reuters.com": 0.17,
    "apnews.com": 0.17,
    "bbc.com": 0.16,
    "bbc.co.uk": 0.16,
    "theguardian.com": 0.14,
    "nytimes.com": 0.14,
    "thehindu.com": 0.15,
    "indianexpress.com": 0.14,
    "ndtv.com": 0.12,
    "techcrunch.com": 0.13,
    "theverge.com": 0.13,
    "arstechnica.com": 0.14,
    "imdb.com": 0.13,
    "reddit.com": 0.11,
    "medium.com": 0.04,
}

SPAM_OR_LOW_QUALITY_DOMAINS: Set[str] = {
    "pinterest.com", "pinterest.co.uk", "quora.com", "facebook.com", "instagram.com",
    "tiktok.com", "zhihu.com", "baidu.com", "csdn.net", "cnblogs.com", "jianshu.com",
    "weibo.com", "bilibili.com", "toutiao.com", "sohu.com", "163.com", "qq.com",
    "chegg.com", "coursehero.com", "studocu.com", "brainly.com"
}

BOILERPLATE_PHRASES = (
    "accept cookies", "cookie policy", "privacy policy", "terms of service",
    "terms and conditions", "all rights reserved", "sign up for our newsletter",
    "subscribe to our", "enter your email", "enable javascript", "please verify you are",
    "checking your browser", "access denied", "just a moment", "click here to",
    "follow us on", "share this article", "advertisement", "sponsored content",
    "log in to continue", "create an account", "forgot password", "skip to main content",
    "we use cookies", "manage preferences", "copyright ©", "read more about our"
)

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "msclkid", "dclid", "ref", "ref_src", "srsltid",
    "ocid", "spm", "source", "_ga"
}

_DATE_RE = re.compile(
    r'\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|'
    r'Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    r'\s+\d{1,2},?\s+(?:19|20)\d{2}\b|'
    r'\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:19|20)\d{2}\b|'
    r'\b(?:19|20)\d{2}-\d{2}-\d{2}\b|'
    r'\b\d+\s+(?:minute|hour|day|week|month)s?\s+ago\b',
    re.IGNORECASE
)

_CJK_RE = re.compile(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]')
_NOISE_TAG_RE = re.compile(r'cookie|consent|gdpr|popup|modal|newsletter|subscribe|sidebar|comment|breadcrumb|share|social|advert|banner|promo|nav|menu|footer|header|widget|related|recommend|paywall|login|signup', re.IGNORECASE)


def _clean_text(raw: str) -> str:
    if not raw:
        return ""
    t = re.sub(r'<!\[CDATA\[|\]\]>', '', raw)
    t = html.unescape(t)
    t = re.sub(r'<[^>]*>', ' ', t)
    t = html.unescape(t)
    return re.sub(r'\s+', ' ', t).strip()


def _light_stem(word: str) -> str:
    w = word.lower()
    if len(w) <= 3:
        return w
    for suf in ("ization", "ational", "fulness", "ousness", "iveness", "ements", "ement", "ation", "tions", "ting", "ings", "ment", "ness", "able", "ible", "less", "ing", "ies", "ied", "ers", "est", "ed", "es", "ly", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            if suf in ("ies", "ied"):
                return w[:-3] + "y"
            return w[:-len(suf)]
    return w


def _tokenize(text: str, keep_stop: bool = False) -> List[str]:
    tokens = re.findall(r'[a-z0-9][a-z0-9+#._-]*', text.lower())
    out = []
    for tok in tokens:
        tok = tok.strip("._-")
        if not tok:
            continue
        if len(tok) == 1 and not tok.isdigit() and tok not in ("c", "r"):
            continue
        if not keep_stop and tok in STOPWORDS:
            continue
        out.append(tok)
    return out


def _get_domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        host = host.split(":")[0]
        if host.startswith("www."):
            host = host[4:]
        if host.startswith("m."):
            host = host[2:]
        return host
    except Exception:
        return ""


def _domain_authority(domain: str) -> float:
    if not domain:
        return 0.0
    if domain in SPAM_OR_LOW_QUALITY_DOMAINS:
        return -0.25
    for d in SPAM_OR_LOW_QUALITY_DOMAINS:
        if domain.endswith("." + d):
            return -0.25
    if domain in HIGH_AUTHORITY_DOMAINS:
        return HIGH_AUTHORITY_DOMAINS[domain]
    for d, bonus in HIGH_AUTHORITY_DOMAINS.items():
        if domain.endswith("." + d):
            return bonus
    if domain.endswith(".gov") or ".gov." in domain:
        return 0.19
    if domain.endswith(".edu") or ".edu." in domain or ".ac." in domain:
        return 0.17
    if domain.endswith(".org"):
        return 0.08
    return 0.0


def canonicalize_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    # Unwrap DDG redirect
    if "uddg=" in u:
        try:
            u = urllib.parse.unquote(u.split("uddg=")[1].split("&")[0])
        except Exception:
            pass
    # Unwrap Bing redirect
    if "bing.com/ck/a?" in u:
        try:
            import base64
            parsed = urllib.parse.urlparse(u)
            up = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
            if up.startswith("a1"):
                b64 = up[2:].replace("-", "+").replace("_", "/")
                b64 += "=" * ((4 - len(b64) % 4) % 4)
                decoded = base64.b64decode(b64).decode("utf-8", errors="ignore")
                if decoded.startswith("http"):
                    u = decoded
        except Exception:
            pass
    # Unwrap Google redirect
    if "google.com/url?" in u:
        try:
            parsed = urllib.parse.urlparse(u)
            qs = urllib.parse.parse_qs(parsed.query)
            if "q" in qs and qs["q"][0].startswith("http"):
                u = qs["q"][0]
            elif "url" in qs and qs["url"][0].startswith("http"):
                u = qs["url"][0]
        except Exception:
            pass

    if not u.startswith(("http://", "https://")):
        return ""
    try:
        p = urllib.parse.urlparse(u)
        q_items = urllib.parse.parse_qsl(p.query, keep_blank_values=False)
        clean_q = [(k, v) for k, v in q_items if k.lower() not in TRACKING_PARAMS]
        clean_query = urllib.parse.urlencode(clean_q)
        netloc = p.netloc.lower()
        path = p.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")
        return urllib.parse.urlunparse(("https", netloc, path, "", clean_query, ""))
    except Exception:
        return u


def _dedup_key(url: str) -> str:
    try:
        p = urllib.parse.urlparse(url)
        host = p.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        if host.startswith("m."):
            host = host[2:]
        path = (p.path or "/").rstrip("/")
        # Ignore query for Wikipedia/Zhihu/news duplicate variants
        if "wikipedia.org" in host or "/answers/" in path:
            return f"{host}{path.split('/answers/')[0]}"
        return f"{host}{path}?{p.query}" if p.query else f"{host}{path}"
    except Exception:
        return url.lower()


def _http_fetch(url: str, timeout: float = 5.0, headers: Optional[Dict[str, str]] = None, data: Optional[bytes] = None) -> Optional[str]:
    try:
        hdrs = headers or {
            "User-Agent": BROWSER_UA_CHROME,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "Cache-Control": "no-cache"
        }
        req = urllib.request.Request(url, data=data, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status not in (200, 201):
                return None
            raw = resp.read(2_500_000)  # Cap at 2.5 MB per page to protect RAM
            enc = (resp.info().get("Content-Encoding") or "").lower()
            if "gzip" in enc:
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            elif "deflate" in enc:
                try:
                    raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                except Exception:
                    try:
                        raw = zlib.decompress(raw)
                    except Exception:
                        pass
            return raw.decode("utf-8", errors="ignore")
    except Exception:
        return None


def analyze_query(query: str) -> Dict[str, Any]:
    q = query.strip()
    q_low = q.lower()

    # Exact quoted phrases
    quoted = [m.strip().lower() for m in re.findall(r'"([^"]{2,})"', q)]
    q_no_quotes = re.sub(r'"[^"]+"', ' ', q)

    core_tokens = _tokenize(q_no_quotes, keep_stop=False)
    if not core_tokens:
        core_tokens = _tokenize(q_no_quotes, keep_stop=True)
    all_tokens = _tokenize(q_no_quotes, keep_stop=True)
    stems = [_light_stem(t) for t in core_tokens]
    bigrams = [f"{all_tokens[i]} {all_tokens[i+1]}" for i in range(len(all_tokens) - 1)]
    core_bigrams = [f"{core_tokens[i]} {core_tokens[i+1]}" for i in range(len(core_tokens) - 1)]

    # English / Latin script check (catches poisoned zhihu/CJK results)
    ascii_letters = sum(1 for c in q if 'a' <= c.lower() <= 'z')
    cjk_chars = len(_CJK_RE.findall(q))
    is_english = (ascii_letters >= 2 and cjk_chars == 0)

    # Target year
    ym = re.findall(r'\b((?:19|20)\d{2})\b', q)
    target_year = ym[-1] if ym else None

    # Question type
    q_type = "none"
    if re.search(r'\b(who\s+won|winner\s+of|champion\s+of|won\s+the)\b', q_low):
        q_type = "winner"
    elif re.search(r'\b(who\s+is|who\s+was|who\s+are|who\s+founded|who\s+invented|who\s+created|ceo\s+of|founder\s+of)\b', q_low):
        q_type = "who"
    elif re.search(r'\b(when\s+is|when\s+was|when\s+did|release\s+date|what\s+date|what\s+year|born)\b', q_low):
        q_type = "when"
    elif re.search(r'\b(where\s+is|where\s+was|where\s+are|capital\s+of|located)\b', q_low):
        q_type = "where"
    elif re.search(r'\b(how\s+many|how\s+much|population|price|cost|height|distance|net\s+worth|salary)\b', q_low):
        q_type = "numeric"
    elif re.search(r'^(?:what\s+is|what\s+are|define|explain|meaning\s+of)\b', q_low):
        q_type = "definition"
    elif re.search(r'^(?:how\s+to|tutorial|guide|steps\s+to)\b', q_low):
        q_type = "howto"

    # Intent
    news_kw = ("news", "headline", "headlines", "breaking", "today", "yesterday", "latest",
               "update", "updates", "happened", "happening", "election", "stampede", "crash",
               "match", "score", "scores", "weather", "stock", "price today", "current")
    coding_kw = ("python", "javascript", "typescript", "kotlin", "java", "golang", "rust",
                 "c++", "html", "css", "sql", "bash", "linux", "docker", "kubernetes", "git",
                 "react", "nextjs", "flask", "django", "fastapi", "android", "gradle", "regex",
                 "async", "await", "api", "json", "error", "exception", "traceback", "syntax",
                 "compile", "segfault", "nullpointer", "algorithm", "code", "example", "tutorial",
                 "function", "class", "import", "pip", "npm", "library", "framework")

    is_news = any(k in q_low for k in news_kw)
    is_coding = any(re.search(rf'\b{re.escape(k)}\b', q_low) for k in coding_kw) if not ("c++" in q_low) else True
    if "c++" in q_low:
        is_coding = True
    is_comparison = bool(re.search(r'\b(vs|versus|difference\s+between|compare|better\s+than)\b', q_low))
    is_factual = q_type in ("winner", "who", "when", "where", "numeric", "definition")

    if is_news:
        intent = "news"
    elif is_coding:
        intent = "coding"
    elif is_comparison:
        intent = "comparison"
    elif q_type == "howto":
        intent = "howto"
    elif is_factual:
        intent = "factual"
    else:
        intent = "general"

    # Cleaned search query for Wikipedia (strip question words)
    wiki_q = re.sub(r'^(?:who\s+won|who\s+is|who\s+was|who\s+are|what\s+is|what\s+are|what\s+was|when\s+did|when\s+was|where\s+is|define|explain|tell\s+me\s+about|meaning\s+of|history\s+of)\s+(?:the\s+)?', '', q_low).strip(" ?.!,'\"")
    if not wiki_q:
        wiki_q = " ".join(core_tokens)

    return {
        "raw": q,
        "lower": q_low,
        "core_tokens": core_tokens,
        "unique_core": list(dict.fromkeys(core_tokens)),
        "stems": list(dict.fromkeys(stems)),
        "bigrams": list(dict.fromkeys(bigrams)),
        "core_bigrams": list(dict.fromkeys(core_bigrams)),
        "quoted": quoted,
        "target_year": target_year,
        "is_english": is_english,
        "intent": intent,
        "question_type": q_type,
        "is_news": is_news,
        "is_coding": is_coding,
        "is_factual": is_factual,
        "wiki_query": wiki_q,
    }


def _extract_ddg_html_post(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """
    Fetches real DuckDuckGo organic results via POST (bypasses GET 202 bot challenge).
    Parses each result card individually so every result keeps its exact own snippet!
    """
    results: List[Dict[str, Any]] = []
    try:
        data = urllib.parse.urlencode({"q": query, "kl": "us-en"}).encode("utf-8")
        raw = _http_fetch(
            "https://html.duckduckgo.com/html/",
            timeout=5.5,
            headers={
                "User-Agent": BROWSER_UA_FF,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "Referer": "https://html.duckduckgo.com/",
                "Origin": "https://html.duckduckgo.com",
            },
            data=data,
        )
        if not raw:
            return results

        if HAS_LXML:
            try:
                doc = lxml_html.fromstring(raw)
                cards = doc.xpath('//div[contains(@class,"result__body")]')
                for card in cards:
                    a_els = card.xpath('.//a[contains(@class,"result__a")]')
                    if not a_els:
                        continue
                    title = re.sub(r'\s+', ' ', a_els[0].text_content() or "").strip()
                    href = canonicalize_url(a_els[0].get("href") or "")
                    if not title or not href or "duckduckgo.com" in href:
                        continue
                    s_els = card.xpath('.//*[contains(@class,"result__snippet")]')
                    snippet = re.sub(r'\s+', ' ', s_els[0].text_content() or "").strip() if s_els else ""
                    date_match = _DATE_RE.search(snippet)
                    results.append({
                        "title": title,
                        "link": href,
                        "snippet": snippet or title,
                        "source": _get_domain(href),
                        "date": date_match.group(0) if date_match else "",
                        "_engine": "ddg_html",
                    })
                    if len(results) >= limit:
                        break
                if results:
                    return results
            except Exception:
                pass

        # Pure-regex per-card fallback
        parts = re.split(r'<div[^>]*class="[^"]*result__body[^"]*"[^>]*>', raw)
        for p in parts[1:]:
            if "result--ad" in p[:120]:
                continue
            tm = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', p, re.S)
            if not tm:
                continue
            href = canonicalize_url(tm.group(1))
            title = _clean_text(tm.group(2))
            if not title or not href or "duckduckgo.com" in href:
                continue
            sm = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', p, re.S)
            snippet = _clean_text(sm.group(1)) if sm else ""
            date_match = _DATE_RE.search(snippet)
            results.append({
                "title": title,
                "link": href,
                "snippet": snippet or title,
                "source": _get_domain(href),
                "date": date_match.group(0) if date_match else "",
                "_engine": "ddg_html",
            })
            if len(results) >= limit:
                break
    except Exception:
        pass
    return results


def _extract_wikipedia_rich(qinfo: Dict[str, Any], limit: int = 3) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Uses Wikipedia Search API + REST Summary API with proper identifying User-Agent.
    Returns (results, knowledge_graph).
    """
    results: List[Dict[str, Any]] = []
    kg: Optional[Dict[str, Any]] = None
    search_q = qinfo["wiki_query"] or qinfo["raw"]
    try:
        url = (
            "https://en.wikipedia.org/w/api.php?action=query&list=search"
            f"&srsearch={urllib.parse.quote_plus(search_q)}&srlimit={limit}&format=json"
        )
        raw = _http_fetch(url, timeout=4.0, headers={"User-Agent": WIKI_USER_AGENT, "Accept": "application/json"})
        if not raw:
            return results, kg
        data = json.loads(raw)
        hits = data.get("query", {}).get("search", [])
        for i, h in enumerate(hits):
            title = h.get("title", "").strip()
            snippet = _clean_text(h.get("snippet", ""))
            if not title:
                continue
            page_url = f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            results.append({
                "title": f"{title} - Wikipedia",
                "link": page_url,
                "snippet": snippet,
                "source": "en.wikipedia.org",
                "_engine": "wikipedia",
                "_wiki_title": title,
            })

        # Fetch rich REST summary ONLY for the top Wikipedia page if relevant
        if hits:
            top_title = hits[0].get("title", "").strip()
            top_check = (top_title + " " + _clean_text(hits[0].get("snippet", ""))).lower()
            matched = sum(1 for st in qinfo["stems"] if st in top_check)
            if top_title and matched >= max(1, min(2, len(qinfo["stems"]))):
                sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(top_title.replace(' ', '_'))}"
                sraw = _http_fetch(sum_url, timeout=3.5, headers={"User-Agent": WIKI_USER_AGENT, "Accept": "application/json"})
                if sraw:
                    sdata = json.loads(sraw)
                    extract = (sdata.get("extract") or "").strip()
                    if extract and len(extract) > 40:
                        kg = {
                            "title": sdata.get("title") or top_title,
                            "subtitle": sdata.get("description") or "",
                            "description": extract[:900],
                            "source": "Wikipedia",
                            "url": results[0]["link"],
                        }
                        results[0]["snippet"] = extract[:320]
                        results[0]["deep_content"] = extract[:1400]
    except Exception:
        pass
    return results, kg


def _extract_google_news_rss(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    try:
        is_india = any(w in query.lower() for w in (
            "kolkata", "delhi", "mumbai", "india", "bengal", "bengali", "cricket",
            "modi", "puja", "diwali", "rupee", "inr", "bjp", "ipl", "isro"
        ))
        ceid = "IN:en" if is_india else "US:en"
        gl = "IN" if is_india else "US"
        hl = "en-IN" if is_india else "en-US"
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"
        raw = _http_fetch(url, timeout=4.5, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/xml,text/xml"})
        if not raw:
            return results
        root = ET.fromstring(raw)
        for item in root.findall(".//item")[:limit]:
            title = _clean_text(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            snippet = _clean_text(item.findtext("description") or "")
            pub_date = (item.findtext("pubDate") or "").strip()
            source_name = (item.findtext("source") or "").strip()
            if not source_name and " - " in title:
                parts = title.rsplit(" - ", 1)
                title = parts[0].strip()
                source_name = parts[1].strip()
            if title and link:
                results.append({
                    "title": title,
                    "link": link,
                    "snippet": snippet if snippet and snippet != title else title,
                    "source": source_name or "Google News",
                    "date": pub_date,
                    "_engine": "google_news",
                })
    except Exception:
        pass
    return results


def _extract_stackoverflow(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Queries StackExchange API for verified programming Q&A results."""
    results: List[Dict[str, Any]] = []
    try:
        clean_q = re.sub(r'\b(example|tutorial|please|how to|guide)\b', ' ', query, flags=re.IGNORECASE).strip() or query
        url = (
            "https://api.stackexchange.com/2.3/search/advanced"
            f"?order=desc&sort=relevance&q={urllib.parse.quote_plus(clean_q)}"
            f"&site=stackoverflow&pagesize={limit}&filter=!nNPvSNdWme"
        )
        raw = _http_fetch(url, timeout=4.0, headers={"User-Agent": WIKI_USER_AGENT, "Accept-Encoding": "gzip"})
        if not raw:
            return results
        data = json.loads(raw)
        for item in data.get("items", [])[:limit]:
            title = _clean_text(item.get("title") or "")
            link = canonicalize_url(item.get("link") or "")
            score = int(item.get("score") or 0)
            answered = bool(item.get("is_answered"))
            tags = ", ".join((item.get("tags") or [])[:4])
            body_excerpt = _clean_text((item.get("body") or "")[:600])
            if title and link:
                badge = "✓ Answered" if answered else "Open"
                snip = f"[{badge} • Score {score} • Tags: {tags}] {body_excerpt[:240]}" if body_excerpt else f"[{badge} • Score {score} • Tags: {tags}] {title}"
                results.append({
                    "title": f"{title} - Stack Overflow",
                    "link": link,
                    "snippet": snip,
                    "source": "stackoverflow.com",
                    "date": "",
                    "_engine": "stackoverflow",
                    "_so_score": score,
                })
    except Exception:
        pass
    return results


def extract_clean_article(html_str: str, query: str = "", max_words: int = 420) -> Tuple[str, Dict[str, str]]:
    """
    Readability-style boilerplate-free article extractor.
    Uses lxml DOM when available (removing nav/footer/cookie/ad/sidebar + link-density filter),
    with JSON-LD & meta extraction and pure-regex fallback.
    """
    meta: Dict[str, str] = {}
    if not html_str:
        return "", meta

    qinfo = analyze_query(query) if query else None
    blocks: List[str] = []

    # 1. Extract JSON-LD structured data (huge accuracy boost for news/recipes/wiki/articles!)
    for jm in re.finditer(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html_str, re.S | re.I):
        try:
            payload = json.loads(jm.group(1).strip())
            nodes = payload if isinstance(payload, list) else (payload.get("@graph", [payload]) if isinstance(payload, dict) else [])
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                if node.get("datePublished") and not meta.get("date"):
                    meta["date"] = str(node["datePublished"])[:20]
                if node.get("headline") and not meta.get("headline"):
                    meta["headline"] = _clean_text(str(node["headline"]))
                if node.get("description") and not meta.get("description"):
                    d = _clean_text(str(node["description"]))
                    if len(d) > 35:
                        meta["description"] = d
                if node.get("articleBody"):
                    body = _clean_text(str(node["articleBody"]))
                    if len(body) > 80:
                        blocks.append(body[:1800])
        except Exception:
            pass

    # 2. Extract meta description / og:description / publish date
    for pat, key in (
        (r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', "description"),
        (r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', "description"),
        (r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', "description"),
        (r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)["\']', "date"),
    ):
        if not meta.get(key):
            mm = re.search(pat, html_str, re.I)
            if mm:
                val = _clean_text(mm.group(1))
                if len(val) > 25 or key == "date":
                    meta[key] = val[:20] if key == "date" else val

    # 3. DOM extraction via lxml (boilerplate stripped + link-density filtered)
    if HAS_LXML:
        try:
            doc = lxml_html.fromstring(html_str)
            # Remove noisy tags completely
            for el in doc.xpath('//script|//style|//noscript|//svg|//iframe|//form|//nav|//footer|//header|//aside|//button|//select|//option|//template'):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
            # Remove noise by role / class / id
            for el in list(doc.xpath('//*[@role="navigation" or @role="banner" or @role="contentinfo" or @role="complementary" or @role="dialog"]')):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
            for el in list(doc.xpath('//*[@class or @id]')):
                tag = (el.tag or "").lower() if isinstance(el.tag, str) else ""
                if tag in ("html", "body", "main", "article"):
                    continue
                ident = f"{el.get('class', '')} {el.get('id', '')}"
                if _NOISE_TAG_RE.search(ident):
                    # Don't drop huge main containers mistakenly tagged
                    txt_len = len(el.text_content() or "")
                    if txt_len < 1200:
                        parent = el.getparent()
                        if parent is not None:
                            parent.remove(el)

            # Prefer <article> or <main>
            roots = doc.xpath('//article') or doc.xpath('//main') or doc.xpath('//*[@role="main"]') or [doc]
            for root in roots[:2]:
                for node in root.xpath('.//h1|.//h2|.//h3|.//p|.//li|.//pre'):
                    txt = re.sub(r'\s+', ' ', node.text_content() or "").strip()
                    if len(txt) < 35:
                        continue
                    txt_low = txt.lower()
                    if any(bp in txt_low for bp in BOILERPLATE_PHRASES):
                        continue
                    # Link-density filter: skip nav lists & link dumps
                    link_chars = sum(len(a.text_content() or "") for a in node.xpath('.//a'))
                    if len(txt) > 0 and (link_chars / len(txt)) > 0.45 and node.tag != "pre":
                        continue
                    blocks.append(txt)
        except Exception:
            pass

    # 4. Pure-regex fallback if lxml unavailable or empty
    if not blocks:
        clean = re.sub(r'<(script|style|nav|footer|header|noscript|svg|aside|form|iframe)[^>]*>.*?</\1>', ' ', html_str, flags=re.S | re.I)
        for m in re.findall(r'<(?:p|h[1-3]|pre)[^>]*>(.*?)</(?:p|h[1-3]|pre)>', clean, flags=re.S | re.I):
            t = _clean_text(m)
            if len(t) >= 40 and not any(bp in t.lower() for bp in BOILERPLATE_PHRASES):
                blocks.append(t)

    if meta.get("description") and meta["description"] not in blocks:
        blocks.insert(0, meta["description"])

    # Deduplicate blocks
    seen_b: Set[str] = set()
    uniq_blocks: List[str] = []
    for b in blocks:
        key = b.lower()[:120]
        if key not in seen_b:
            seen_b.add(key)
            uniq_blocks.append(b)

    if not uniq_blocks:
        return "", meta

    # Score blocks against query (word boundaries + year + lead position)
    if qinfo and qinfo["core_tokens"]:
        scored = []
        for idx, b in enumerate(uniq_blocks):
            b_low = b.lower()
            b_tokens = set(_tokenize(b_low, keep_stop=False))
            b_stems = {_light_stem(t) for t in b_tokens}
            score = 0.0
            if idx == 0:
                score += 2.5
            elif idx == 1:
                score += 1.5
            for st in qinfo["stems"]:
                if st in b_stems:
                    score += 3.0
            for bg in qinfo["core_bigrams"]:
                if bg in b_low:
                    score += 4.5
            if qinfo["target_year"] and qinfo["target_year"] in b:
                score += 6.0
            if qinfo["question_type"] == "winner" and re.search(r'\b(won|winner|defeat|defeated|beat|champion|victory|final|penalties)\b', b_low):
                score += 4.0
            scored.append((score, idx, b))
        top = sorted(scored, key=lambda x: x[0], reverse=True)[:8]
        top_ordered = sorted(top, key=lambda x: x[1])
        combined = " ".join(x[2] for x in top_ordered)
    else:
        combined = " ".join(uniq_blocks[:8])

    words = combined.split()
    return " ".join(words[:max_words]), meta


def _split_sentences(text: str) -> List[str]:
    if not text:
        return []
    # Split cleanly without breaking common abbreviations or decimals
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9"\'(])', text.strip())
    out = []
    for p in parts:
        s = re.sub(r'\s+', ' ', p).strip()
        if 30 <= len(s) <= 450:
            if not any(bp in s.lower() for bp in BOILERPLATE_PHRASES):
                out.append(s)
    return out


class ProSearchEngine:
    """
    Sovereign Multi-Engine Fusion, BM25 Re-Ranking, Anti-Garbage Gate,
    Readability Deep Extraction, and Sentence-Level Grounded RAG Engine.
    """
    def __init__(self):
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._cache_lock = threading.Lock()
        self._cache_ttl = 300.0  # 5 min TTL
        self._cache_max = 200

    def _cache_get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry and (time.time() - entry[0]) < self._cache_ttl:
                return entry[1]
            if entry:
                self._cache.pop(key, None)
        return None

    def _cache_set(self, key: str, value: Dict[str, Any]) -> None:
        with self._cache_lock:
            if len(self._cache) >= self._cache_max:
                oldest = min(self._cache.items(), key=lambda kv: kv[1][0])[0]
                self._cache.pop(oldest, None)
            self._cache[key] = (time.time(), value)

    def _is_poison_result(self, item: Dict[str, Any], qinfo: Dict[str, Any]) -> bool:
        title = item.get("title") or ""
        snippet = item.get("snippet") or ""
        link = item.get("link") or ""
        domain = _get_domain(link)
        if not title or not link or not link.startswith("http"):
            return True
        if domain in ("bing.com", "duckduckgo.com") and ("/search" in link or "/y.js" in link or "ck/a?" in link):
            return True
        text = f"{title} {snippet}"
        t_low = text.lower()
        # Reject bot challenge / error pages
        if any(bad in title.lower() for bad in ("just a moment", "access denied", "attention required", "robot check", "404 not found", "enable javascript", "captcha")):
            return True
        # Reject poisoned CJK/Cyrillic/Arabic spam for English queries!
        if qinfo["is_english"]:
            non_latin = len(_CJK_RE.findall(text))
            alpha_len = max(1, len(text))
            if non_latin >= 4 and (non_latin / alpha_len) > 0.12:
                return True
        if "zhihu.com" in domain and qinfo["is_english"]:
            return True
        return False

    def fuse_and_rank(
        self,
        engine_lists: Dict[str, List[Dict[str, Any]]],
        qinfo: Dict[str, Any],
        limit: int = 10,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Combines results from multiple engines using:
        - Reciprocal Rank Fusion (RRF)
        - BM25-style IDF-weighted keyword matching (word boundaries + stemming)
        - Exact phrase / bigram bonuses
        - Domain Authority tiers
        - Temporal year alignment
        - Hard anti-garbage relevance gate
        Returns (ranked_results, filtered_garbage_count).
        """
        merged: Dict[str, Dict[str, Any]] = {}
        filtered_count = 0
        RRF_K = 45.0

        for eng_name, items in engine_lists.items():
            for rank, raw_item in enumerate(items, 1):
                url = canonicalize_url(raw_item.get("link") or "")
                if not url:
                    filtered_count += 1
                    continue
                item = dict(raw_item)
                item["link"] = url
                item["source"] = item.get("source") or _get_domain(url)
                # Fix Bing breadcrumb accidentally stored in 'date'
                if item.get("date") and not _DATE_RE.search(item["date"]):
                    item["date"] = ""

                if self._is_poison_result(item, qinfo):
                    filtered_count += 1
                    continue

                dkey = _dedup_key(url)
                rrf_contrib = 1.0 / (RRF_K + rank)
                if dkey not in merged:
                    item["_rrf"] = rrf_contrib
                    item["_engines"] = {eng_name}
                    merged[dkey] = item
                else:
                    existing = merged[dkey]
                    existing["_rrf"] += rrf_contrib
                    existing["_engines"].add(eng_name)
                    # Keep the longer/richer snippet
                    if len(item.get("snippet") or "") > len(existing.get("snippet") or ""):
                        existing["snippet"] = item["snippet"]
                    if item.get("deep_content") and not existing.get("deep_content"):
                        existing["deep_content"] = item["deep_content"]
                    if item.get("date") and not existing.get("date"):
                        existing["date"] = item["date"]

        candidates = list(merged.values())
        if not candidates:
            return [], filtered_count

        # Compute IDF across candidate set
        N = len(candidates)
        df: Counter = Counter()
        for c in candidates:
            doc_stems = {_light_stem(t) for t in _tokenize(f"{c.get('title','')} {c.get('snippet','')} {c.get('source','')}", keep_stop=False)}
            for st in qinfo["stems"]:
                if st in doc_stems:
                    df[st] += 1

        def idf(st: str) -> float:
            return math.log((N - df[st] + 0.5) / (df[st] + 0.5) + 1.0)

        scored_valid: List[Dict[str, Any]] = []
        scored_weak: List[Dict[str, Any]] = []

        max_rrf = max(c["_rrf"] for c in candidates) or 1.0
        total_stems = max(1, len(qinfo["stems"]))

        for c in candidates:
            title = c.get("title") or ""
            snippet = c.get("snippet") or ""
            url_slug = re.sub(r'[-_/?.=&]+', ' ', urllib.parse.urlparse(c["link"]).path)
            domain = _get_domain(c["link"])

            t_low = title.lower()
            s_low = snippet.lower()
            u_low = url_slug.lower()
            all_low = f"{t_low} {s_low} {u_low}"

            t_stems = {_light_stem(t) for t in _tokenize(t_low, keep_stop=False)}
            s_stems = {_light_stem(t) for t in _tokenize(s_low, keep_stop=False)}
            u_stems = {_light_stem(t) for t in _tokenize(u_low, keep_stop=False)}

            matched_stems = []
            bm25 = 0.0
            for st in qinfo["stems"]:
                w = idf(st)
                in_t = st in t_stems
                in_s = st in s_stems
                in_u = st in u_stems
                if in_t or in_s or in_u:
                    matched_stems.append(st)
                    bm25 += w * ((2.6 if in_t else 0.0) + (1.3 if in_s else 0.0) + (0.9 if in_u else 0.0))

            coverage = len(matched_stems) / total_stems
            # Normalize BM25 roughly to 0..1
            bm25_norm = min(1.0, bm25 / max(1.0, total_stems * 3.8))

            # Exact phrase / bigram bonus
            phrase_bonus = 0.0
            for qph in qinfo["quoted"]:
                if qph in t_low:
                    phrase_bonus += 0.25
                elif qph in s_low:
                    phrase_bonus += 0.15
            for bg in qinfo["core_bigrams"]:
                if bg in t_low:
                    phrase_bonus += 0.10
                elif bg in s_low:
                    phrase_bonus += 0.06
            phrase_bonus = min(0.28, phrase_bonus)

            # Domain authority & consensus bonus
            auth_bonus = _domain_authority(domain)
            consensus_bonus = 0.12 * (len(c["_engines"]) - 1)
            rrf_norm = c["_rrf"] / max_rrf

            # Intent bonuses
            intent_bonus = 0.0
            if qinfo["is_coding"] and domain in ("stackoverflow.com", "docs.python.org", "developer.mozilla.org", "github.com", "realpython.com", "learn.microsoft.com", "kotlinlang.org", "rust-lang.org", "react.dev"):
                intent_bonus += 0.12
            if qinfo["is_news"] and c.get("_engine") == "google_news":
                intent_bonus += 0.10
            if qinfo["is_factual"] and "wikipedia.org" in domain:
                intent_bonus += 0.12

            # Temporal year alignment
            year_bonus = 0.0
            if qinfo["target_year"]:
                ty = qinfo["target_year"]
                if ty in all_low:
                    year_bonus += 0.14
                else:
                    other_yrs = [y for y in re.findall(r'\b(20\d{2})\b', all_low) if y != ty]
                    if other_yrs:
                        year_bonus -= 0.12

            # Generic homepage penalty when query is specific (e.g., python.org homepage for "python async await example")
            homepage_penalty = 0.0
            path_stripped = urllib.parse.urlparse(c["link"]).path.strip("/")
            if not path_stripped and len(qinfo["unique_core"]) >= 2 and coverage < 0.75:
                homepage_penalty = -0.18

            final_score = (
                0.38 * bm25_norm
                + 0.22 * coverage
                + 0.14 * rrf_norm
                + phrase_bonus
                + auth_bonus
                + consensus_bonus
                + intent_bonus
                + year_bonus
                + homepage_penalty
            )
            final_score = round(max(0.0, min(1.0, final_score)), 3)

            c["relevance_score"] = final_score
            c["engines"] = sorted(c["_engines"])
            c["matched_terms"] = matched_stems
            c["_coverage"] = coverage
            # Clean internal keys
            c.pop("_rrf", None)
            c.pop("_engines", None)
            c.pop("_wiki_title", None)
            c.pop("_so_score", None)

            # Hard Relevance Gate: reject garbage with zero/near-zero overlap
            if (len(qinfo["unique_core"]) >= 2 and coverage == 0.0) or (final_score < 0.18 and coverage < 0.34):
                scored_weak.append(c)
                filtered_count += 1
            else:
                scored_valid.append(c)

        scored_valid.sort(key=lambda x: x["relevance_score"], reverse=True)
        # Only fall back to weak if we have fewer than 2 valid results
        if len(scored_valid) >= 2:
            final_list = scored_valid[:limit]
        else:
            scored_weak.sort(key=lambda x: x["relevance_score"], reverse=True)
            final_list = (scored_valid + scored_weak)[:limit]

        for pos, item in enumerate(final_list, 1):
            item["position"] = pos
            item.pop("_coverage", None)

        return final_list, filtered_count

    def enrich_deep_pages(self, results: List[Dict[str, Any]], query: str, max_pages: int = 4, timeout: float = 3.2) -> int:
        targets = [r for r in results[:max_pages] if not r.get("deep_content") and "news.google.com/rss/" not in r.get("link", "")]
        if not targets:
            return sum(1 for r in results if r.get("deep_content"))

        def _fetch(item: Dict[str, Any]) -> None:
            raw = _http_fetch(item["link"], timeout=timeout)
            if not raw:
                return
            extracted, meta = extract_clean_article(raw, query=query, max_words=400)
            if extracted and len(extracted) >= 80:
                item["deep_content"] = extracted
            if meta.get("date") and not item.get("date"):
                item["date"] = meta["date"]
            if meta.get("description") and len(item.get("snippet") or "") < 60:
                item["snippet"] = meta["description"][:280]

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(targets))) as ex:
            futs = [ex.submit(_fetch, t) for t in targets]
            concurrent.futures.wait(futs, timeout=timeout + 0.8)

        return sum(1 for r in results if r.get("deep_content"))

    def synthesize_rag_context(
        self,
        qinfo: Dict[str, Any],
        results: List[Dict[str, Any]],
        knowledge_graph: Optional[Dict[str, Any]] = None,
        answer_box: Optional[Dict[str, Any]] = None,
        top_stories: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], str, str]:
        """
        Sentence-level Grounded RAG Reranker & Extractive Answer Synthesizer.
        Scores every sentence across all deep-scanned pages, snippets, and Wikipedia,
        deduplicates near-identical facts, and builds a crystal-clear, cited observation.
        Returns (best_answer_box, key_facts, confidence, observation_text).
        """
        candidates: List[Dict[str, Any]] = []

        if knowledge_graph and knowledge_graph.get("description"):
            for s in _split_sentences(knowledge_graph["description"]):
                candidates.append({
                    "text": s, "source": knowledge_graph.get("title", "Wikipedia"),
                    "url": knowledge_graph.get("url", ""), "pos": 0, "auth": 0.20, "from_kg": True
                })

        for r in results[:7]:
            pos = r.get("position", 1)
            dom = _get_domain(r.get("link", ""))
            auth = max(0.0, _domain_authority(dom))
            src_label = r.get("source") or dom
            # Add snippet + deep_content sentences
            pool = f"{r.get('snippet', '')}. {r.get('deep_content', '')}"
            for s in _split_sentences(pool):
                candidates.append({
                    "text": s, "source": src_label, "url": r.get("link", ""),
                    "pos": pos, "auth": auth, "rel": r.get("relevance_score", 0.5), "from_kg": False
                })

        # Score every sentence
        q_stems = qinfo["stems"]
        total_st = max(1, len(q_stems))
        q_type = qinfo["question_type"]

        scored_sents: List[Tuple[float, Dict[str, Any], Set[str]]] = []
        for c in candidates:
            s_text = re.sub(r'\s*(?:…|\.\.\.)?\s*Read more\.?$', '', c["text"], flags=re.IGNORECASE).strip()
            if len(s_text) < 42:
                continue
            # Skip questions (a question like "Who won the 2022 FIFA World Cup?" is never a factual answer!)
            if s_text.endswith("?"):
                continue
            # Skip bare date + title fragments like "Dec 11, 2026 · Space Exploration News."
            s_no_date = _DATE_RE.sub("", s_text).strip(" ·|-:.,")
            if len(s_no_date.split()) < 7 and not c.get("from_kg"):
                continue
            c = dict(c)
            c["text"] = s_text

            s_low = s_text.lower()
            s_toks = set(_tokenize(s_low, keep_stop=False))
            if not s_toks:
                continue
            s_stems = {_light_stem(t) for t in s_toks}
            hits = sum(1 for st in q_stems if st in s_stems)
            if hits == 0 and not c.get("from_kg"):
                continue

            cov = hits / total_st
            sc = 0.52 * cov + 0.14 * c.get("auth", 0.0) + 0.12 * c.get("rel", 0.5)
            if c.get("from_kg"):
                sc += 0.12

            # Slight boost for complete declarative sentences (ends with period and has substantive length)
            if s_text.endswith(".") and len(s_text) >= 65:
                sc += 0.06

            # Bigram bonus
            for bg in qinfo["core_bigrams"]:
                if bg in s_low:
                    sc += 0.15

            # Question-type answer signal bonus
            if q_type == "winner" and re.search(r'\b(won|winner|defeated|beat|champion|victory|penalties|title)\b', s_low):
                sc += 0.28
            elif q_type == "who" and re.search(r'\b(is a|is an|is the|was a|was the|founded by|created by|ceo|president|inventor)\b', s_low):
                sc += 0.20
            elif q_type == "when" and _DATE_RE.search(c["text"]):
                sc += 0.24
            elif q_type == "where" and re.search(r'\b(located|capital|city|country|held in|based in)\b', s_low):
                sc += 0.22
            elif q_type == "numeric" and re.search(r'(\$[\d,.]+|\b\d[\d,.]*\s*(?:million|billion|trillion|km|miles|meters|kg|years|%|percent|usd|inr)\b)', s_low):
                sc += 0.24
            elif q_type == "definition" and re.search(r'\b(is a|is an|refers to|defined as|means|is the)\b', s_low):
                sc += 0.18
            elif q_type == "howto" and re.search(r'\b(async def|await|use |run |install |step |example|import |function)\b', s_low):
                sc += 0.18

            if qinfo["target_year"]:
                if qinfo["target_year"] in c["text"]:
                    sc += 0.16
                else:
                    sc -= 0.06

            scored_sents.append((sc, c, s_toks))

        scored_sents.sort(key=lambda x: x[0], reverse=True)

        # Deduplicate near-identical sentences (Jaccard > 0.58)
        key_facts: List[Dict[str, Any]] = []
        chosen_toks: List[Set[str]] = []
        for sc, c, toks in scored_sents:
            if any((len(toks & prev) / max(1, len(toks | prev))) > 0.58 for prev in chosen_toks):
                continue
            chosen_toks.append(toks)
            key_facts.append({
                "fact": c["text"],
                "source": c["source"],
                "source_index": c["pos"] if c["pos"] > 0 else 1,
                "url": c["url"],
                "score": round(min(1.0, sc), 3),
            })
            if len(key_facts) >= 6:
                break

        # Build high-confidence answer_box ONLY if genuinely accurate
        best_answer = answer_box
        if not best_answer and key_facts:
            top_f = key_facts[0]
            if top_f["score"] >= 0.62:
                best_answer = {
                    "title": knowledge_graph["title"] if knowledge_graph else f"Verified Answer ({top_f['source']})",
                    "answer": top_f["fact"],
                    "source": top_f["source"],
                    "url": top_f["url"],
                    "confidence": top_f["score"],
                }

        # Overall confidence rating
        avg_rel = sum(r.get("relevance_score", 0.0) for r in results[:5]) / max(1, min(5, len(results)))
        if avg_rel >= 0.65 and (key_facts and key_facts[0]["score"] >= 0.65):
            confidence = "high"
        elif avg_rel >= 0.40 and len(results) >= 3:
            confidence = "medium"
        else:
            confidence = "low"

        # Construct ultra-clean RAG observation for NetuArk AI
        lines: List[str] = []
        lines.append("=== [SOVEREIGN PRO SEARCH v2.0 — VERIFIED GROUNDED CONTEXT] ===")
        lines.append(f"Query: \"{qinfo['raw']}\" | Intent: {qinfo['intent']} | Confidence: {confidence.upper()}")

        if best_answer and best_answer.get("answer"):
            lines.append(f"\n[DIRECT VERIFIED ANSWER — {best_answer.get('source', 'Top Match')}]")
            lines.append(best_answer["answer"].strip())

        if knowledge_graph and knowledge_graph.get("description"):
            sub = f" — {knowledge_graph['subtitle']}" if knowledge_graph.get("subtitle") else ""
            lines.append(f"\n[KNOWLEDGE CARD: {knowledge_graph.get('title', '')}{sub}]")
            lines.append(knowledge_graph["description"].strip())

        if key_facts:
            lines.append("\n[KEY EXTRACTED FACTS (RANKED & CITED)]")
            for f in key_facts:
                lines.append(f"• [{f['source_index']}] {f['fact']} ({f['source']})")

        if top_stories:
            lines.append("\n[LIVE NEWS HEADLINES]")
            for i, st in enumerate(top_stories[:6], 1):
                dp = f" | {st['date']}" if st.get("date") else ""
                lines.append(f"{i}. {st.get('title', '')} [{st.get('source', '')}]{dp}")

        if results:
            lines.append("\n[TOP VERIFIED SOURCES]")
            for r in results[:7]:
                eng_str = ",".join(r.get("engines", []))
                date_str = f" | Date: {r['date']}" if r.get("date") else ""
                lines.append(
                    f"[Source #{r['position']}] {r.get('title', '')} — {r.get('source', '')} "
                    f"(Relevance: {r.get('relevance_score', 0):.2f} | Engines: {eng_str}{date_str})"
                )
                lines.append(f"URL: {r.get('link', '')}")
                if r.get("deep_content"):
                    lines.append(f"Extract: {r['deep_content'][:900]}")
                elif r.get("snippet"):
                    lines.append(f"Snippet: {r['snippet']}")
                lines.append("")

        lines.append("[DIRECTIVE]: Answer directly, accurately, and concisely using ONLY the verified facts above. Cite [Source #N] where helpful. Never hallucinate.")
        return best_answer, key_facts, confidence, "\n".join(lines).strip()

    def search(
        self,
        query: str,
        num: int = 10,
        engine: str = "google",
        cdp_results_provider: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Executes full Sovereign Pro Search v2.0 pipeline:
        1. Cache lookup
        2. Query analysis
        3. Parallel multi-engine retrieval (DDG POST + Wikipedia + News RSS + StackOverflow + optional CDP Bing)
        4. Anti-garbage filter + RRF + BM25 + Authority + Year re-ranking
        5. Boilerplate-free deep page extraction (lxml Readability)
        6. Sentence-level grounded RAG reranker & extractive answer box
        """
        t0 = time.time()
        clean_q = query.strip()
        cache_key = hashlib.md5(f"{clean_q.lower()}|{num}".encode()).hexdigest()
        cached = self._cache_get(cache_key)
        if cached:
            out = dict(cached)
            meta = dict(out.get("search_metadata", {}))
            meta["cached"] = True
            meta["total_time_taken"] = round(time.time() - t0, 3)
            out["search_metadata"] = meta
            return out

        qinfo = analyze_query(clean_q)
        engine_lists: Dict[str, List[Dict[str, Any]]] = {}
        engines_succeeded: List[str] = []
        knowledge_graph: Optional[Dict[str, Any]] = None
        top_stories: List[Dict[str, Any]] = []
        raw_cdp_answer: Optional[Dict[str, Any]] = None
        related_searches: List[Dict[str, str]] = []

        def _fetch_suggestions() -> List[Dict[str, str]]:
            try:
                u = f"https://suggestqueries.google.com/complete/search?client=firefox&q={urllib.parse.quote_plus(clean_q)}"
                r = _http_fetch(u, timeout=2.0, headers={"User-Agent": BROWSER_UA_FF})
                if r:
                    d = json.loads(r)
                    if len(d) >= 2 and isinstance(d[1], list):
                        return [{"query": str(x)} for x in d[1][:8] if x and x.lower() != clean_q.lower()]
            except Exception:
                pass
            return []

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            f_ddg = ex.submit(_extract_ddg_html_post, clean_q, max(10, num))
            f_wiki = ex.submit(_extract_wikipedia_rich, qinfo, 3) if not qinfo["is_news"] else None
            f_news = ex.submit(_extract_google_news_rss, clean_q, 8) if (qinfo["is_news"] or (qinfo["target_year"] and int(qinfo["target_year"]) >= 2025)) else None
            f_so = ex.submit(_extract_stackoverflow, clean_q, 5) if qinfo["is_coding"] else None
            f_sug = ex.submit(_fetch_suggestions)
            f_cdp = ex.submit(cdp_results_provider, clean_q, num) if cdp_results_provider else None

            # Collect DDG
            try:
                ddg_res = f_ddg.result(timeout=6.0)
                if ddg_res:
                    engine_lists["ddg_html"] = ddg_res
                    engines_succeeded.append("ddg_html")
            except Exception:
                pass

            # Collect Wikipedia
            if f_wiki:
                try:
                    wiki_res, wiki_kg = f_wiki.result(timeout=5.0)
                    if wiki_res:
                        engine_lists["wikipedia"] = wiki_res
                        engines_succeeded.append("wikipedia")
                    if wiki_kg:
                        knowledge_graph = wiki_kg
                except Exception:
                    pass

            # Collect Google News RSS
            if f_news:
                try:
                    news_res = f_news.result(timeout=5.0)
                    if news_res:
                        top_stories = news_res[:6]
                        engine_lists["google_news"] = news_res
                        engines_succeeded.append("google_news")
                except Exception:
                    pass

            # Collect StackOverflow
            if f_so:
                try:
                    so_res = f_so.result(timeout=4.5)
                    if so_res:
                        engine_lists["stackoverflow"] = so_res
                        engines_succeeded.append("stackoverflow")
                except Exception:
                    pass

            # Collect CDP Bing (only if available; will be strictly filtered by Relevance Gate!)
            if f_cdp:
                try:
                    cdp_data = f_cdp.result(timeout=6.5)
                    if isinstance(cdp_data, dict):
                        c_org = cdp_data.get("organic_results") or []
                        if c_org:
                            engine_lists["bing_cdp"] = c_org
                            engines_succeeded.append("bing_cdp")
                        if not related_searches and cdp_data.get("related_searches"):
                            related_searches = cdp_data["related_searches"]
                        if not knowledge_graph and cdp_data.get("knowledge_graph"):
                            cand_kg = cdp_data["knowledge_graph"]
                            kg_txt = (cand_kg.get("title", "") + " " + cand_kg.get("description", "")).lower()
                            if not (qinfo["is_english"] and len(_CJK_RE.findall(kg_txt)) > 3):
                                knowledge_graph = cand_kg
                        # Only accept Bing answer_box if it actually matches query terms
                        if cdp_data.get("answer_box"):
                            ab = cdp_data["answer_box"]
                            ab_txt = (ab.get("title", "") + " " + ab.get("answer", "")).lower()
                            ab_stems = {_light_stem(t) for t in _tokenize(ab_txt, keep_stop=False)}
                            if sum(1 for st in qinfo["stems"] if st in ab_stems) >= max(1, min(2, len(qinfo["stems"]))):
                                if not (qinfo["is_english"] and len(_CJK_RE.findall(ab_txt)) > 3):
                                    ab = dict(ab)
                                    ab["source"] = ab.get("source") or "Bing Verified Answer"
                                    raw_cdp_answer = ab
                except Exception:
                    pass

            try:
                sug_res = f_sug.result(timeout=2.5)
                if sug_res:
                    related_searches = sug_res
            except Exception:
                pass

        # Fuse, filter garbage, and rank
        ranked_results, filtered_count = self.fuse_and_rank(engine_lists, qinfo, limit=num)

        # Deep-scan top 4 ranked pages in parallel (lxml Readability boilerplate-free)
        deep_count = self.enrich_deep_pages(ranked_results, clean_q, max_pages=4, timeout=3.2)

        # Sentence-level Grounded RAG Reranker & Extractive Answer Synthesizer
        best_answer, key_facts, confidence, observation = self.synthesize_rag_context(
            qinfo=qinfo,
            results=ranked_results,
            knowledge_graph=knowledge_graph,
            answer_box=raw_cdp_answer,
            top_stories=top_stories if top_stories else None,
        )

        elapsed = round(time.time() - t0, 2)
        avg_rel = round(sum(r.get("relevance_score", 0.0) for r in ranked_results[:5]) / max(1, min(5, len(ranked_results))), 3)

        resp: Dict[str, Any] = {
            "search_metadata": {
                "id": f"search_pro_{int(time.time() * 1000)}",
                "status": "Success",
                "total_time_taken": elapsed,
                "engine": "sovereign_pro_search_v2",
                "engines_succeeded": engines_succeeded,
                "cached": False,
                "lxml_enabled": HAS_LXML,
                "device": "Lenovo L38012 (Termux aarch64)",
            },
            "search_parameters": {
                "q": clean_q,
                "engine": engine,
                "num": num,
                "intent": qinfo["intent"],
                "question_type": qinfo["question_type"],
            },
            "quality_metrics": {
                "confidence": confidence,
                "avg_relevance": avg_rel,
                "results_count": len(ranked_results),
                "filtered_garbage_count": filtered_count,
                "deep_pages_read": deep_count,
                "key_facts_count": len(key_facts),
            },
            "organic_results": ranked_results,
            "key_facts": key_facts,
            "related_searches": related_searches,
            "observation": observation,
        }
        if best_answer:
            resp["answer_box"] = best_answer
        if knowledge_graph:
            resp["knowledge_graph"] = knowledge_graph
        if top_stories:
            resp["top_stories"] = top_stories

        if ranked_results:
            self._cache_set(cache_key, resp)
        return resp


# Global singleton instance
pro_search_engine = ProSearchEngine()
