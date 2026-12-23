"""
API lookup utilities for verifying academic references.

Supports:
  - CrossRef API (DOI resolution, metadata search)
  - Semantic Scholar API (title-based search)

All functions return a standardised result dict.
"""

import re
import threading
import time
import urllib.parse

import requests

CROSSREF_API = "https://api.crossref.org/works"
SEMANTIC_SCHOLAR_API = "https://api.semanticscholar.org/graph/v1/paper/search"
SEMANTIC_SCHOLAR_BATCH = "https://api.semanticscholar.org/graph/v1/paper/batch"

# Polite pool: identify ourselves
HEADERS = {
    "User-Agent": "ReferenceChecker/1.0 (mailto:reference-checker@example.com)"
}

_SS_API_KEY = None


def set_ss_api_key(key):
    """Set Semantic Scholar API key for higher rate limits."""
    global _SS_API_KEY
    _SS_API_KEY = key

# ── rate limiter ─────────────────────────────────────────────────────────


class _RateLimiter:
    """Global rate limiter for API calls shared across threads."""

    def __init__(self, min_interval=1.0):
        self._min_interval = min_interval
        self._last_call = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            now = time.time()
            elapsed = now - self._last_call
            if elapsed < self._min_interval:
                time.sleep(self._min_interval - elapsed)
            self._last_call = time.time()


_SS_RATE_LIMITER = _RateLimiter()

# ── helpers ─────────────────────────────────────────────────────────────────


def _request_with_retry(url, max_retries=3, base_delay=1.0, **kwargs):
    """GET request with retry on transient failures (429, 5xx, timeout, connection errors).

    Returns a Response on success, or the last response after exhausting retries.
    Returns None if all attempts failed with connection-level exceptions.
    """
    last_response = None
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, **kwargs)
            if resp.status_code not in (429,) and resp.status_code < 500:
                return resp
            last_response = resp
        except (requests.ConnectionError, requests.Timeout):
            pass
        if attempt < max_retries - 1:
            time.sleep(base_delay * (2 ** attempt))
    return last_response


def _clean_title(title):
    """Normalise a title for comparison: lowercase, strip punctuation, collapse space."""
    if not title:
        return ""
    t = title.lower()
    t = re.sub(r"[^\w\s]", "", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _title_similarity(t1, t2):
    """Dice coefficient on word bigrams for order-aware title matching."""
    if not t1 or not t2:
        return 0.0
    w1 = _clean_title(t1).split()
    w2 = _clean_title(t2).split()
    if not w1 or not w2:
        return 0.0
    if len(w1) < 2 or len(w2) < 2:
        s1, s2 = set(w1), set(w2)
        return len(s1 & s2) / len(s1 | s2) if s1 and s2 else 0.0
    bigrams1 = set(zip(w1, w1[1:]))
    bigrams2 = set(zip(w2, w2[1:]))
    intersection = bigrams1 & bigrams2
    return 2.0 * len(intersection) / (len(bigrams1) + len(bigrams2))


def _extract_first_author_lastname(authors_raw):
    """Extract the first author's last name from a raw author string."""
    if not authors_raw:
        return ""
    text = authors_raw.strip()
    # "Last, F." pattern
    m = re.match(r"([A-Z][a-zà-üëöïéèê]+),\s", text)
    if m:
        return m.group(1).lower()
    # "Initials Last" pattern — one or more initials ("J. Smith", "J. A. Voogt",
    # "T. R. H. Holmes")
    m = re.match(r"(?:[A-Z]\.\s*)+([A-Z][A-Za-zà-üëöïéèê'-]+)", text)
    if m:
        return m.group(1).lower()
    # "F. Last" pattern
    m = re.match(r"[A-Z]\.\s+([A-Z][a-zà-üëöïéèê]+)", text)
    if m:
        return m.group(1).lower()
    # "First Last" or "First Middle Last" pattern
    m = re.match(r"[A-Z][a-zà-üë]+\s+[A-Z]\.?\s+([A-Z][a-zà-üë]+)", text)
    if m:
        return m.group(1).lower()
    m = re.match(r"[A-Z][a-zà-üë]+\s+([A-Z][a-zà-üë]+)", text)
    if m:
        return m.group(1).lower()
    return ""


def _extract_lastname_from_full(name):
    """Extract last name from a full name string (First Last or Last, First)."""
    if not name:
        return ""
    name = name.strip()
    # "Last, First"
    if "," in name:
        return name.split(",")[0].strip().lower()
    # "First Last" — last word
    parts = name.split()
    return parts[-1].lower() if parts else ""


def _extract_single_lastname(part):
    """Extract the last name from a single-author string."""
    part = part.strip().strip(",")
    if not part:
        return None
    if re.match(r'^et\s+al\.?$', part, re.IGNORECASE):
        return None
    # "et al" at end — real name precedes it
    et_al = re.search(r'\s+et\s+al\.?$', part, re.IGNORECASE)
    if et_al:
        part = part[:et_al.start()]
    m = re.match(r"([A-Za-zà-üëöïéèê'-]+)\s*,\s*[A-Z]", part)
    if m:
        return m.group(1).lower()
    # "Initials Last" — one or more initials ("F. Last", "J. A. Voogt",
    # "T. R. H. Holmes"). Must come before the single-initial rule, which
    # would otherwise return the second initial as the surname.
    m = re.match(r"(?:[A-Z]\.\s*)+([A-Z][A-Za-zà-üëöïéèê'-]+)", part)
    if m:
        return m.group(1).lower()
    m = re.match(r"[A-Z]\.\s*([A-Za-zà-üëöïéèê'-]+)", part)
    if m:
        return m.group(1).lower()
    words = part.split()
    if words:
        last = words[-1].strip(".,; ")
        # IEEE "Last I." format: if the last word is initials, take the word
        # before it as the last name (e.g. "Smith J." -> "Smith").
        if re.match(r'^[A-Z]\.?(?:[A-Z]\.?)*$', last) and len(words) > 1:
            return words[0].strip(".,; ").lower()
        return last.lower()
    return None


def _extract_all_author_lastnames(authors_raw):
    """Extract all authors' last names from a raw author string.

    Handles APA ('Last, F., Last, F.'), IEEE ('F. Last, F. Last'),
    and mixed formats including 'and'/'&' separators.
    """
    if not authors_raw:
        return []
    text = authors_raw.strip()
    text = re.sub(r'(?:,\s*)?(?:and|&)\s+', '; ', text)
    parts = [p.strip() for p in text.split(';') if p.strip()]
    names = []
    for part in parts:
        subparts = [s.strip() for s in part.split(", ") if s.strip()]
        for sp in subparts:
            if re.match(r'^[A-Z]\.(?:\s*[A-Z]\.)*$', sp):
                continue
            last = _extract_single_lastname(sp)
            if last:
                names.append(last)
    seen = set()
    return [n for n in names if not (n in seen or seen.add(n))]


def _make_result(found=False, **kwargs):
    """Build a standardised result dict."""
    return {
        "found": found,
        "confidence": None,
        "title_match": None,
        "author_match": None,
        "year_match": None,
        "matched_title": None,
        "matched_authors": None,
        "matched_year": None,
        "source": None,
        "doi_resolved": None,
        "url": None,
        "error": None,
        **kwargs,
    }


# ── CrossRef ────────────────────────────────────────────────────────────────


def lookup_doi(doi, timeout=15):
    """Resolve a DOI via CrossRef API."""
    url = f"{CROSSREF_API}/{urllib.parse.quote(doi.strip())}"
    try:
        resp = _request_with_retry(url, timeout=timeout, headers=HEADERS)
        if resp is None:
            return _make_result(found=False, error="CrossRef DOI lookup failed after retries")
        if resp.status_code == 404:
            return _make_result(found=False, error="DOI not found on CrossRef")
        if resp.status_code != 200:
            return _make_result(found=False, error=f"CrossRef HTTP {resp.status_code}")
        data = resp.json()
        msg = data.get("message", {})
        return _from_crossref_message(msg, source="crossref_doi")
    except Exception as e:
        return _make_result(found=False, error=str(e))


def search_crossref(title, authors=None, year=None, timeout=15):
    """Search CrossRef by title, optionally filtering by author/year."""
    params = {"query.title": title, "rows": 5}
    if year:
        params["filter"] = f"from-pub-date:{year}"

    try:
        resp = _request_with_retry(
            CROSSREF_API, params=params, headers=HEADERS, timeout=timeout
        )
        if resp is None:
            return _make_result(found=False, error="CrossRef search failed after retries")
        if resp.status_code != 200:
            return _make_result(found=False, error=f"CrossRef HTTP {resp.status_code}")
        data = resp.json()
        items = data.get("message", {}).get("items", [])
        if not items:
            return _make_result(found=False, error="No results from CrossRef")

        # Score results against our reference
        best = None
        best_score = -1
        for item in items:
            score = _score_crossref_item(item, title, authors, year)
            if score > best_score:
                best_score = score
                best = item

        if best and best_score > 0.3:
            r = _from_crossref_message(best, source="crossref_search")
            r["confidence"] = "high" if best_score > 0.7 else "medium"
            return r

        return _make_result(found=False, error="No good match from CrossRef")

    except Exception as e:
        return _make_result(found=False, error=str(e))


def _from_crossref_message(msg, source="crossref"):
    """Convert a CrossRef message object to our standard result."""
    title_list = msg.get("title", [])
    title = title_list[0] if title_list else None
    authors = []
    for author in msg.get("author", []):
        given = author.get("given", "")
        family = author.get("family", "")
        parts = []
        if given:
            parts.append(given)
        if family:
            parts.append(family)
        if parts:
            authors.append(" ".join(parts))
    year = None
    date_parts = msg.get("published-print", {}).get("date-parts")
    if not date_parts:
        date_parts = msg.get("published-online", {}).get("date-parts")
    if not date_parts:
        date_parts = msg.get("issued", {}).get("date-parts")
    if date_parts and date_parts[0]:
        year = date_parts[0][0]

    doi = msg.get("DOI")
    urls = msg.get("URL")
    return _make_result(
        found=True,
        matched_title=title,
        matched_authors=authors,
        matched_year=year,
        source=source,
        doi_resolved=doi,
        url=urls,
    )


def _score_crossref_item(item, ref_title, ref_authors, ref_year):
    """Score how well a CrossRef item matches our reference."""
    score = 0.0
    title_list = item.get("title", [])
    item_title = title_list[0] if title_list else ""
    if ref_title and item_title:
        sim = _title_similarity(ref_title, item_title)
        score += sim * 0.6

    if ref_year:
        date_parts = (
            item.get("published-print", {}).get("date-parts")
            or item.get("published-online", {}).get("date-parts")
            or item.get("issued", {}).get("date-parts")
        )
        item_year = date_parts[0][0] if date_parts and date_parts[0] else None
        if item_year and abs(item_year - ref_year) <= 1:
            score += 0.2

    if ref_authors:
        ref_lasts = _extract_all_author_lastnames(ref_authors)
        item_authors = item.get("author", [])
        item_families = [a.get("family", "").lower() for a in item_authors if a.get("family")]
        if ref_lasts and item_families:
            for rl in ref_lasts:
                if any(rl == if_ or (len(rl) > 3 and if_.startswith(rl[:3])) for if_ in item_families):
                    score += 0.2
                    break

    return score


# ── Semantic Scholar ────────────────────────────────────────────────────────


def search_semantic_scholar(title, authors=None, year=None, timeout=15):
    """Search Semantic Scholar by title."""
    params = {
        "query": title,
        "limit": 5,
        "fields": "title,authors,year,externalIds,url,abstract",
    }
    if year:
        params["year"] = f"{year}-{year}"

    _SS_RATE_LIMITER.wait()

    headers = dict(HEADERS)
    if _SS_API_KEY:
        headers["x-api-key"] = _SS_API_KEY

    try:
        resp = _request_with_retry(
            SEMANTIC_SCHOLAR_API, params=params, headers=headers, timeout=timeout
        )
        if resp is None:
            return _make_result(found=False, error="Semantic Scholar search failed after retries")
        if resp.status_code == 429:
            return _make_result(found=False, error="Rate limited by Semantic Scholar")
        if resp.status_code != 200:
            return _make_result(found=False, error=f"Semantic Scholar HTTP {resp.status_code}")
        data = resp.json()
        items = data.get("data", [])
        if not items:
            return _make_result(found=False, error="No results from Semantic Scholar")

        best = None
        best_score = -1
        for item in items:
            score = _score_ss_item(item, title, authors, year)
            if score > best_score:
                best_score = score
                best = item

        if best and best_score > 0.3:
            r = _from_ss_item(best)
            r["confidence"] = "high" if best_score > 0.7 else "medium"
            return r

        return _make_result(found=False, error="No good match from Semantic Scholar")

    except Exception as e:
        return _make_result(found=False, error=str(e))


def _from_ss_item(item):
    """Convert a Semantic Scholar item to our standard result."""
    authors = [a.get("name", "") for a in item.get("authors", []) if a.get("name")]
    ext_ids = item.get("externalIds", {}) or {}
    return _make_result(
        found=True,
        matched_title=item.get("title"),
        matched_authors=authors,
        matched_year=item.get("year"),
        source="semantic_scholar",
        doi_resolved=ext_ids.get("DOI"),
        url=item.get("url") or ext_ids.get("DOI"),
    )


def _score_ss_item(item, ref_title, ref_authors, ref_year):
    """Score how well a Semantic Scholar item matches."""
    score = 0.0
    item_title = item.get("title", "")
    if ref_title and item_title:
        sim = _title_similarity(ref_title, item_title)
        score += sim * 0.6

    if ref_year and item.get("year"):
        if abs(item["year"] - ref_year) <= 1:
            score += 0.2

    if ref_authors:
        ref_lasts = _extract_all_author_lastnames(ref_authors)
        item_authors = item.get("authors", [])
        item_lastnames = [
            _extract_lastname_from_full(a.get("name", ""))
            for a in item_authors if a.get("name")
        ]
        item_lastnames = [n for n in item_lastnames if n]
        if ref_lasts and item_lastnames:
            for rl in ref_lasts:
                if any(rl == il or (len(rl) > 3 and il.startswith(rl[:3])) for il in item_lastnames):
                    score += 0.2
                    break

    return score


# ── combined lookup ─────────────────────────────────────────────────────────


def _is_good_match(match):
    """Return True if a match is good enough that further lookups aren't needed."""
    if match is None:
        return False
    if match.get("confidence") != "high":
        return False
    ts = match.get("title_score")
    if ts is not None and ts <= 0.7:
        return False
    am = match.get("author_match")
    if am is not None and not am:
        return False
    yd = match.get("year_diff")
    if yd is not None and yd > 1:
        return False
    return True


def _is_better_match(new, current):
    """Return True if new match is better than current (or current is None)."""
    if current is None:
        return True
    conf = {"high": 3, "medium": 2, "low": 1}
    nc = conf.get(new.get("confidence"), 0)
    cc = conf.get(current.get("confidence"), 0)
    if nc != cc:
        return nc > cc
    ts_new = new.get("title_score") or 0
    ts_cur = current.get("title_score") or 0
    return ts_new > ts_cur


def lookup_reference(ref, timeout=15):
    """
    Look up a single parsed reference using available APIs.

    Tries all methods (DOI resolution, CrossRef search, Semantic Scholar)
    and returns the best match across all of them.

    Strategy:
      1. CrossRef DOI lookup (if DOI available)
      2. CrossRef search by title (if title available)
      3. Semantic Scholar search by title (if title available)
    """
    result = {
        "lookups": [],
        "best_match": None,
        "overall_found": False,
        "overall_confidence": None,
    }

    title = ref.get("title")
    authors_raw = ref.get("authors_raw")
    year = ref.get("year")
    doi = ref.get("doi")

    best = None

    # 1. DOI lookup (most reliable when DOI is correct)
    if doi:
        r = lookup_doi(doi, timeout=timeout)
        result["lookups"].append({"method": "crossref_doi", "result": r})
        if r["found"]:
            _enrich_match(r, ref)
            if r.get("confidence") is None:
                r["confidence"] = "high"
            if _is_better_match(r, best):
                best = r

    # 2. CrossRef search
    if title:
        r = search_crossref(title, authors=authors_raw, year=year, timeout=timeout)
        result["lookups"].append({"method": "crossref_search", "result": r})
        if r["found"]:
            _enrich_match(r, ref)
            if _is_better_match(r, best):
                best = r

    # 3. Semantic Scholar (skip if we already have a confirmed-quality match)
    if title and not _is_good_match(best):
        r = search_semantic_scholar(title, authors=authors_raw, year=year, timeout=timeout)
        result["lookups"].append({"method": "semantic_scholar", "result": r})
        if r["found"]:
            _enrich_match(r, ref)
            if _is_better_match(r, best):
                best = r

    if best:
        result["best_match"] = best
        result["overall_found"] = True
        result["overall_confidence"] = best.get("confidence", "medium")
    else:
        result["overall_found"] = False
        result["overall_confidence"] = "low"

    return result


def _enrich_match(match, ref):
    """Add match quality signals to a result."""
    if match.get("matched_title") and ref.get("title"):
        score = _title_similarity(match["matched_title"], ref["title"])
        match["title_score"] = round(score, 4)
        match["title_match"] = score > 0.7
    if match.get("matched_year") and ref.get("year"):
        diff = abs(match["matched_year"] - ref["year"])
        match["year_diff"] = diff
        match["year_match"] = diff <= 1
    if match.get("matched_authors") and ref.get("authors_raw"):
        ref_lasts = _extract_all_author_lastnames(ref["authors_raw"])
        match_lasts = [
            _extract_lastname_from_full(a) for a in match["matched_authors"] if a
        ]
        match_lasts = [n for n in match_lasts if n]
        if ref_lasts and match_lasts:
            matched = sum(
                1
                for rl in ref_lasts
                if any(
                    rl == ml or (len(rl) > 3 and ml.startswith(rl[:3]))
                    for ml in match_lasts
                )
            )
            majority = max(1, (len(ref_lasts) + 1) // 2)
            first_matches = any(
                ref_lasts[0] == ml or (len(ref_lasts[0]) > 3 and ml.startswith(ref_lasts[0][:3]))
                for ml in match_lasts
            )
            match["author_score"] = round(matched / len(ref_lasts), 4)
            match["author_match"] = matched >= majority and first_matches


def lookup_batch(refs, delay=1.0, timeout=15):
    """
    Look up a list of parsed references sequentially.
    Returns a list of (ref_index, result) pairs.
    """
    results = []
    for i, ref in enumerate(refs):
        r = lookup_reference(ref, timeout=timeout)
        results.append((i, r))
        if i < len(refs) - 1:
            time.sleep(delay)
    return results
