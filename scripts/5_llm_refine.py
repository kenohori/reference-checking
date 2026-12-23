#!/usr/bin/env python3
"""
Refine reference verdicts using an LLM (OpenAI-compatible API).

For each problematic reference (suspicious / hallucinated), this script
builds a structured prompt, calls the LLM, and stores the LLM's verdict
back in the assessment JSON.

Usage:
    python scripts/5_llm_refine.py assessments/*.json
    python scripts/5_llm_refine.py assessments/thesis.json --model gpt-4o-mini
    python scripts/5_llm_refine.py assessments/*.json --dry-run   # just print prompts
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None

try:
    from scripts.utils.search import search_web, build_query
except ImportError:
    search_web = None
    build_query = None

from scripts.utils.config import get as config_get


def _clean_urls(text):
    """Remove PDF extraction artifacts (spaces) from within URLs."""
    if not text:
        return text
    text = re.sub(r'(https?)\s*:\s*/\s*/\s*', r'\1://', text)
    # Iteratively merge space-separated tokens that look like URL path segments
    while True:
        new_text = re.sub(
            r'(https?://[\w./~%-]+)\s+([\w./~%-]+)', r'\1\2', text
        )
        if new_text == text:
            break
        text = new_text
    return text


_CURRENT_DATE = datetime.now().strftime("%B %d, %Y")

SYSTEM_PROMPT = f"""You are an academic reference verifier. Determine whether a cited reference is real or likely fabricated.

Current date: {_CURRENT_DATE}

First, reason step by step about each piece of evidence: the raw text, parsed fields,
API match scores (title, author, year), and any web search results. Cite specific scores
and discrepancies that support your conclusion.

Then output valid JSON only, no other text:
{{"verdict": "CONFIRMED", "reasoning": "Step-by-step analysis citing specific evidence..."}}
or
{{"verdict": "SUSPICIOUS", "reasoning": "Step-by-step analysis citing specific evidence..."}}
or
{{"verdict": "HALLUCINATED", "reasoning": "Step-by-step analysis citing specific evidence..."}}

Do not include any text outside the JSON object. Do not include ``` markers."""


def build_prompt(ref, assessment, search_results=None):
    """Build the user prompt for a single reference."""
    raw = _clean_urls(ref.get('raw', 'N/A'))
    lines = [
        "Determine whether this reference is real or fabricated.",
        "",
        f"Raw: {raw}",
    ]

    title = ref.get("title")
    if title:
        lines.append(f"Title: {title}")

    year = ref.get("year")
    if year:
        lines.append(f"Year: {year}")

    authors = ref.get("authors_raw")
    if authors:
        lines.append(f"Authors: {authors}")

    doi = ref.get("doi")
    if doi:
        lines.append(f"DOI: {doi}")

    lookup = ref.get("lookup", {})
    best = lookup.get("best_match")
    if best:
        lines.append(f"")
        lines.append(f"API lookup match: {best.get('matched_title', 'N/A')}")
        lines.append(f"  Confidence: {lookup.get('overall_confidence', 'N/A')}")
        if best.get("title_score") is not None:
            lines.append(f"  Title score: {best['title_score']} {'✓' if best.get('title_match') else '✗'}")
        elif best.get("title_match") is not None:
            lines.append(f"  Title matches: {best['title_match']}")
        if best.get("author_score") is not None:
            matched = best.get("matched_authors")
            author_line = f"  Author score: {best['author_score']} {'✓' if best.get('author_match') else '✗'}"
            if matched:
                author_line += f"  (API authors: {'; '.join(matched[:5])}"
                if len(matched) > 5:
                    author_line += ", ..."
                author_line += ")"
            lines.append(author_line)
        elif best.get("author_match") is not None:
            lines.append(f"  Author matches: {best['author_match']}")
        if best.get("year_diff") is not None:
            lines.append(f"  Year diff: {best['year_diff']} {'✓' if best.get('year_match') else '✗'}")
        elif best.get("year_match") is not None:
            lines.append(f"  Year matches: {best['year_match']}")
        if best.get("doi_resolved"):
            lines.append(f"  Resolved DOI: {best['doi_resolved']}")
        if best.get("url"):
            lines.append(f"  URL: {best['url']}")
    else:
        lines.append(f"")
        lines.append(f"API lookup: No results found")

    if search_results:
        lines.append("")
        lines.append("Web search results:")
        for i, r in enumerate(search_results, 1):
            title = r.get("title", "")
            url = r.get("url", "")
            snippet = r.get("snippet", "")
            lines.append(f"{i}. \"{title}\"")
            lines.append(f"   URL: {url}")
            if snippet:
                lines.append(f"   Snippet: {snippet[:300]}")

    lines.append(f"")
    lines.append(f"Note: author_score matches last names only — the API author list above shows full names.")
    lines.append(f"Compare the reference's first name initials against the API's full first names to detect fabricated names.")
    lines.append(f"")
    lines.append(f"Auto-verdict: {assessment.get('verdict', 'unknown')}")
    lines.append(f"")
    lines.append("After your reasoning, output ONLY valid JSON on its own line like: {\"verdict\": \"CONFIRMED|SUSPICIOUS|HALLUCINATED\", \"reasoning\": \"...\"}")

    return "\n".join(lines)


def call_llm(prompt, model, base_url, api_key, timeout=30, debug=False):
    """Call an OpenAI-compatible chat completions API."""
    if requests is None:
        print("  ✗ 'requests' library required. Install with: pip install requests")
        return None

    headers = {
        "Content-Type": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 6000,
    }

    try:
        resp = requests.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers=headers,
            json=payload,
            timeout=timeout,
        )
        if resp.status_code != 200:
            detail = resp.text[:300]
            # Try to extract error message from response
            try:
                detail = resp.json().get("error", {}).get("message", detail)
            except Exception:
                pass
            print(f"  ✗ API error {resp.status_code}: {detail}")
            return None

        data = resp.json()
        if debug:
            import json as _json
            reasoning = (data.get("choices", [{}])[0].get("message", {}).get("reasoning_content") or "")
            verdict_preview = ""
            # Try to show the verdict if content has it
            try:
                v = json.loads(data["choices"][0]["message"].get("content", "{}"))
                verdict_preview = f" → {v.get('verdict', '?')}"
            except Exception:
                pass
            print(f"\n  [DEBUG reasoning]{verdict_preview}")
            # Print reasoning in chunks to avoid truncation
            if reasoning:
                for line in reasoning.split("\n"):
                    print(f"    {line}")
            else:
                print(f"    (no reasoning_content returned)")
            print(f"  [DEBUG content]: {data['choices'][0]['message'].get('content', '')[:500]}")

        if not data.get("choices"):
            print(f"  ✗ No choices in API response: {str(data)[:300]}")
            return None, None

        message = data["choices"][0].get("message", {})
        content = (message.get("content") or "").strip()

        # DeepSeek puts chain-of-thought in reasoning_content, final answer in content.
        reasoning = (message.get("reasoning_content") or "").strip()
        full_text = content + "\n" + reasoning

        parsed = None

        # Search for JSON only in `content` (the response), NOT in `full_text`
        # which includes DeepSeek's reasoning_content (chain-of-thought may contain
        # braces and markdown that confuse extraction).
        search_text = content or ""

        # Attempt 1: direct JSON parse of content
        if search_text:
            try:
                parsed = json.loads(search_text)
            except json.JSONDecodeError:
                pass

        # Attempt 2: extract JSON from markdown code block in content
        if parsed is None:
            import re as _re
            m = _re.search(r'```(?:json)?\s*(\{.*?\})\s*```', search_text, _re.DOTALL)
            if m:
                try:
                    parsed = json.loads(m.group(1))
                except json.JSONDecodeError:
                    pass

        # Attempt 3: find first { ... } block in content
        if parsed is None:
            brace_start = search_text.find('{')
            brace_end = search_text.rfind('}')
            if brace_start != -1 and brace_end > brace_start:
                try:
                    parsed = json.loads(search_text[brace_start:brace_end + 1])
                except json.JSONDecodeError:
                    pass

        if parsed is None:
            print(f"  ✗ Could not parse LLM response as JSON")
            if debug:
                print(f"  [DEBUG full response]: {full_text[:600]}")
            return None, None

        return parsed, message

    except requests.Timeout:
        print(f"  ✗ API request timed out after {timeout}s")
        return None, None
    except Exception as e:
        print(f"  ✗ API request failed: {e}")
        return None, None


def refine_assessment(assessment_path, model, base_url, api_key, dry_run=False, delay=0.5, debug=False, search=True, search_delay=1.0):
    """Refine a single assessment JSON by querying the LLM for problematic refs."""
    data = json.loads(assessment_path.read_text(encoding="utf-8"))
    refs = data.get("references", [])
    assessments_list = data.get("assessments", [])

    if not assessments_list:
        print(f"→ {assessment_path.name}: no assessments found (run 4_assess_references first)")
        return data

    problematic = [
        (i, ref, asc)
        for i, (ref, asc) in enumerate(zip(refs, assessments_list))
        if asc.get("verdict") in ("suspicious", "hallucinated")
        and not ref.get("llm_refinement")  # keep earlier refinements on re-runs
    ]

    if not problematic:
        print(f"→ {assessment_path.name}: no problematic refs to refine")
        return data

    if search and search_web is None:
        print("  \u26a0 Web search unavailable (scripts.utils.search not found)")
        search = False

    print(f"\n{assessment_path.name}: {len(problematic)} refs to refine")

    web_searches = 0
    updated = 0
    for idx, ref, asc in problematic:
        ref_num = asc.get("index", idx) + 1
        search_results = None

        if search:
            needs_search = not asc.get("lookup_found")
            if not needs_search:
                conf = asc.get("lookup_confidence")
                ts = asc.get("title_score")
                aus = asc.get("author_score")
                yd = asc.get("year_diff")
                if conf in ("low", "medium"):
                    needs_search = True
                elif (ts is not None and ts < 0.7) or (aus is not None and aus < 1.0) or (yd is not None and yd > 1):
                    needs_search = True
            if needs_search:
                query = build_query(ref.get("title"), ref.get("authors_raw"), ref.get("doi"), ref.get("year")) if build_query else ""
                if query:
                    print(f"  Ref #{ref_num}: searching...", end=" ", flush=True)
                    search_results = search_web(query)
                    if search_results:
                        print(f"{len(search_results)} results", end=" ", flush=True)
                    else:
                        print("no results", end=" ", flush=True)
                    web_searches += 1
                    if web_searches > 1:
                        time.sleep(search_delay)

        prompt = build_prompt(ref, asc, search_results)

        if dry_run:
            print(f"\n{'='*60}")
            print(f"Ref #{ref_num} prompt:")
            print(prompt)
            print(f"{'='*60}")
            continue

        print(f"  Ref #{ref_num} ({asc.get('verdict')}) ...", end=" ", flush=True)
        result = call_llm(prompt, model, base_url, api_key, debug=debug)

        if result is None or result[0] is None:
            print("skipped (API error)")
            continue

        parsed, raw_message = result
        llm_verdict = parsed.get("verdict", "UNKNOWN").upper()
        reasoning = parsed.get("reasoning", "")

        ref["llm_refinement"] = {
            "verdict": llm_verdict,
            "reasoning": reasoning,
            "parsed_response": parsed,
            "raw_content": raw_message.get("content", ""),
            "reasoning_content": raw_message.get("reasoning_content", ""),
            "model": model,
            "refined_at": datetime.now().isoformat(),
        }
        if search_results is not None:
            ref["llm_refinement"]["web_search_results"] = search_results
        asc["verdict"] = llm_verdict.lower()
        updated += 1
        print(f"\n  Ref #{ref_num} ({asc.get('verdict')}) → {llm_verdict}")
        if reasoning:
            for line in reasoning.split("\n"):
                print(f"    {line}")
        print()

        time.sleep(delay)

    data["verdict_counts"] = _count_verdicts(assessments_list)
    data["llm_refinement_summary"] = _summarize_llm(refs, assessments_list)

    if not dry_run and updated > 0:
        assessment_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"  → Updated {assessment_path.name} with {updated} LLM refinements")
        print(f"  → Final verdicts: {data['verdict_counts']}")

    return data


def _count_verdicts(assessments):
    counts = {}
    for a in assessments:
        v = a.get("verdict", "unknown")
        counts[v] = counts.get(v, 0) + 1
    return counts


def _summarize_llm(refs, assessments):
    """Summarise LLM refinement results."""
    total = sum(1 for r in refs if r.get("llm_refinement"))
    counts = {}
    for r in refs:
        llm = r.get("llm_refinement")
        if llm:
            v = llm.get("verdict", "UNKNOWN")
            counts[v] = counts.get(v, 0) + 1
    return {
        "total_refined": total,
        "verdicts": counts,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Refine reference verdicts using an LLM"
    )
    parser.add_argument("files", nargs="+", help="Assessment JSON file(s)")
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Delay in seconds between API calls (default: 0.5)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print prompts without calling the API",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print raw LLM responses for debugging",
    )
    parser.add_argument(
        "--no-search",
        action="store_false",
        dest="search",
        help="Disable web search for API-missed refs",
    )
    parser.add_argument(
        "--search-delay",
        type=float,
        default=1.0,
        help="Delay in seconds between web searches (default: 1.0)",
    )
    args = parser.parse_args()

    model = config_get("llm.model", "gpt-4o-mini")
    base_url = config_get("llm.base_url", "https://api.openai.com/v1")
    api_key = config_get("llm.api_key")

    if not api_key and not args.dry_run:
        print("Error: no API key provided. Add llm.api_key to config.local.json, "
              "or set OPENAI_API_KEY / LLM_API_KEY environment variable")
        sys.exit(1)

    files = [Path(f) for f in args.files]

    for f in files:
        refine_assessment(
            f,
            model=model,
            base_url=base_url,
            api_key=api_key,
            dry_run=args.dry_run,
            delay=args.delay,
            debug=args.debug,
            search=args.search,
            search_delay=args.search_delay,
        )


if __name__ == "__main__":
    main()
