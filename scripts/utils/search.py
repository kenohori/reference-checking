"""
Web search for reference verification.

Uses DuckDuckGo (free, no API key) by default.
Results are cached locally with a 7-day TTL.
"""

import hashlib
import json
import re
import time
from pathlib import Path

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "search_cache"
CACHE_TTL = 86400 * 7


def _cache_key(query):
    return hashlib.md5(query.encode()).hexdigest()


def _read_cache(query):
    key = _cache_key(query)
    cache_file = CACHE_DIR / f"{key}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text())
            if time.time() - data.get("ts", 0) < CACHE_TTL:
                return data.get("results")
        except (json.JSONDecodeError, KeyError, OSError):
            pass
    return None


def _write_cache(query, results):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        key = _cache_key(query)
        cache_file = CACHE_DIR / f"{key}.json"
        cache_file.write_text(
            json.dumps({"ts": time.time(), "results": results, "query": query})
        )
    except OSError:
        pass


def search_web(query, max_results=3):
    """Search the web and return list of {title, url, snippet} dicts."""
    cached = _read_cache(query)
    if cached is not None:
        return cached

    try:
        from ddgs import DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS
        except ImportError:
            print("  \u26a0 Web search unavailable. Install: pip install ddgs")
            return []

    try:
        results = []
        with DDGS() as ddgs:
            for i, r in enumerate(ddgs.text(query, region="wt-wt", max_results=max_results)):
                results.append({
                    "title": (r.get("title") or "").strip(),
                    "url": (r.get("href") or "").strip(),
                    "snippet": (r.get("body") or "").strip(),
                })
        _write_cache(query, results)
        return results
    except Exception as e:
        print(f"  \u26a0 Web search failed: {e}")
        return []


def _extract_first_lastname(authors_raw):
    """Extract the first author's last name from a raw author string."""
    if not authors_raw:
        return ""
    text = authors_raw.strip()
    m = re.match(r"([A-Za-z][a-z]+),\s", text)
    if m:
        return m.group(1)
    m = re.match(r"[A-Z]\.\s+([A-Za-z][a-z]+)", text)
    if m:
        return m.group(1)
    words = text.split()
    return words[-1].strip(".,; ") if words else ""


def build_query(title, authors_raw, doi=None, year=None):
    """Build a targeted web search query from reference fields."""
    parts = []
    if title:
        clean = re.sub(r"[^\w\s]", "", title).strip()
        if clean and len(clean) > 5:
            words = clean.split()
            if 3 <= len(words) <= 10:
                parts.append(f'"{clean}"')
            elif len(words) > 10:
                parts.append(clean)
            else:
                parts.append(clean)
    if year:
        parts.append(str(year))
    parts.append("publication")
    last = _extract_first_lastname(authors_raw)
    if last:
        parts.append(last)
    if not parts and doi:
        parts.append(doi)
    return " ".join(parts) if parts else ""
