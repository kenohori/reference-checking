#!/usr/bin/env python3
"""
Refine parsed references using an LLM (OpenAI-compatible API).

Full re-parsing step for references where the regex parser produced
poor-quality output. Handles:
  - Venue swallowing volume/issue/pages/DOI
  - Titles with trailing punctuation or soft-hyphen artifacts
  - Concatenated references (multiple refs merged into one raw field)
  - Missing or corrupted author/year parsing

Uses DeepSeek (or any model with separate reasoning_content) for
reliable structured JSON output. Falls back to regex-only extraction
for the 80-92% of refs that parse correctly.

Usage:
    python scripts/2b_llm_parse_refine.py parsed/*.json
    python scripts/2b_llm_parse_refine.py parsed/refs.json --dry-run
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

from scripts.utils.config import get as config_get


_SYSTEM_PROMPT = (
    "You are a reference parser. Given raw bibliographic text, split into "
    "individual references and extract all fields.\n\n"
    "Rules:\n"
    "- If the raw text contains multiple references, split them. "
    "Return each as a separate object in the array.\n"
    '- Authors: preserve original formatting as a string '
    '(e.g. "Smith, J., & Jones, M.")\n'
    "- Year: 4-digit integer, or null if not found\n"
    "- Title: the full title, no trailing punctuation\n"
    "- Venue: just the journal/conference/book name \u2014 "
    'no "In:", no volume/issue/pages/DOI/URL/date/location\n'
    "- Raw: reconstruct the original citation text for each ref individually\n"
    "- DOI: if present, extract it\n"
    "- If a field is unclear, set to null\n"
    "- Only return real bibliographic entries (skip prose, captions, figure notes)\n\n"
    "Return a JSON array. "
    "Example: "
    '[{"raw":"Smith, J. (2020). Title. Journal, 1(2), 3-4.",'
    '"authors_raw":"Smith, J.",'
    '"year":2020,"title":"Title","venue":"Journal","doi":"10.1234/abc"}]'
)


def _needs_refinement(ref):
    """Check if a reference likely has parsing errors."""
    title = ref.get("title")
    authors = ref.get("authors_raw")
    year = ref.get("year")
    venue = ref.get("venue")

    if not title:
        return True, "Missing title"
    if len(title) < 10:
        return True, f"Title too short ({len(title)} chars)"
    if len(title) > 250:
        return True, "Title suspiciously long (may contain venue)"
    if (re.match(r"^\d+\s*\(\d+\)", title) or re.search(r"\bpp?\.\s*\d", title)
            or re.match(r"^https?://", title)):
        return True, "Title looks like a parsing artifact (volume/pages/URL)"
    if (re.search(r"\b(?:URL|Accessed|Retrieved|doi)\s*$", title, re.I)
            or re.search(r"\bn\.\s?d\.", title, re.I)):
        return True, "Title ends with access metadata (URL/accessed/n.d.)"
    if venue and len(venue) > 100:
        return True, "Venue suspiciously long (may contain title text)"
    if not authors or len(authors) < 3:
        return True, "Authors not extracted"
    if not year:
        return True, "Missing year"
    if venue and title.lower().startswith(venue.lower()[:20]):
        return True, "Title appears to start with venue name"

    return False, None


def _clean_text(text):
    """Remove PDF extraction artifacts from text."""
    if not text:
        return ""
    t = re.sub(r"\u00ad\s*", "", text)
    t = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", t)
    return t


def build_prompt(ref):
    """Build prompt for a single reference (may contain multiple concatenated refs)."""
    raw = _clean_text(ref.get("raw", ""))
    parts = [
        "Split and extract all fields from this reference text.",
        "If it contains multiple references, split them. "
        "Reconstruct the raw citation text for each one.",
        "",
        f"Raw: {raw}",
        "Current fields (may be wrong):",
        f"  Authors: {ref.get('authors_raw') or 'null'}",
        f"  Year: {ref.get('year') or 'null'}",
        f"  Title: {ref.get('title') or 'null'}",
        f"  Venue: {ref.get('venue') or 'null'}",
        f"  DOI: {ref.get('doi') or 'null'}",
        "",
        "Return a JSON array of extracted references with fields: "
        "raw, authors_raw, year, title, venue, doi",
    ]
    return "\n".join(parts)


def call_llm(prompt, model, base_url, api_key, timeout=90):
    """Call an OpenAI-compatible chat completions API.

    Returns parsed JSON (array) or None on failure.
    """
    if requests is None:
        print("  \u2717 'requests' library required")
        return None

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 8000,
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
            try:
                detail = resp.json().get("error", {}).get("message", detail)
            except Exception:
                pass
            print(f"API error {resp.status_code}: {detail}")
            return None

        data = resp.json()
        if not data.get("choices"):
            return None

        message = data["choices"][0].get("message", {})
        content = (message.get("content") or "").strip()
        reasoning = (message.get("reasoning_content") or "").strip()

        # Search `content` first (DeepSeek's final answer); fall back to
        # `reasoning_content` only when content is empty, since some models
        # put the whole answer there.
        parsed = _extract_json(content)
        if parsed is None and not content and reasoning:
            parsed = _extract_json(reasoning)
        if parsed is None:
            return None
        return parsed

    except requests.Timeout:
        print(f"API request timed out")
        return None
    except Exception as e:
        print(f"API request failed: {e}")
        return None


def _extract_json(text):
    """Extract JSON (array preferred, single object accepted) from model output."""
    # Direct parse
    try:
        obj = json.loads(text)
        if isinstance(obj, (list, dict)):
            return obj
    except json.JSONDecodeError:
        pass

    # Code block (array)
    m = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # Code block (object)
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass

    # Fallback: array in text
    array_start = text.find("[")
    array_end = text.rfind("]")
    if array_start != -1 and array_end > array_start:
        try:
            obj = json.loads(text[array_start : array_end + 1])
            if isinstance(obj, list):
                return obj
        except json.JSONDecodeError:
            pass

    # Fallback: single object
    obj_start = text.find("{")
    obj_end = text.rfind("}")
    if obj_start != -1 and obj_end > obj_start:
        try:
            obj = json.loads(text[obj_start : obj_end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    return None


def _apply_fields(ref, fields):
    """Update ref dict with extracted fields. Returns list of changed field names."""
    changed = []
    for field in ("raw", "authors_raw", "year", "title", "venue", "doi"):
        if field not in fields or fields[field] is None:
            continue
        new = fields[field]
        old = ref.get(field)
        if field == "year":
            try:
                new = int(new)
            except (TypeError, ValueError):
                continue
        if str(old) != str(new):
            ref[field] = new
            changed.append(field)
    return changed


def _make_new_ref(fields, style):
    """Create a new reference dict from LLM-extracted fields."""
    return {
        "raw": fields.get("raw") or "",
        "authors_raw": fields.get("authors_raw"),
        "year": fields.get("year"),
        "title": fields.get("title"),
        "venue": fields.get("venue") or None,
        "volume": None,
        "issue": None,
        "pages": None,
        "doi": fields.get("doi"),
        "url": None,
        "publisher": None,
        "ref_type": None,
        "style": style,
        "llm_split": True,
    }


def refine_parsing_file(input_path, model, base_url, api_key, dry_run=False, skip_existing=True):
    """Refine parsing of a single parsed JSON file from step 2."""
    data = json.loads(input_path.read_text(encoding="utf-8"))
    refs = data.get("references", [])
    style = data.get("style")

    if not refs:
        print(f"\u2192 {input_path.name}: no references found")
        return data

    to_refine = []
    for i, ref in enumerate(refs):
        if skip_existing and ref.get("llm_parsing_refinement"):
            continue
        if ref.get("llm_split"):
            continue
        needs, reason = _needs_refinement(ref)
        if needs:
            to_refine.append((i, ref, reason))

    if not to_refine:
        print(f"\u2192 {input_path.name}: all {len(refs)} refs parsed cleanly, no refinement needed")
        return data

    print(f"\n{input_path.name}: {len(to_refine)}/{len(refs)} refs need LLM re-parsing")

    total_extra = 0

    # Process in reverse index order so insertions don't shift remaining indices
    for idx, ref, reason in reversed(to_refine):
        ref_num = idx + 1
        prompt = build_prompt(ref)

        if dry_run:
            print(f"\n{'─' * 60}")
            print(f"Ref #{ref_num} ({reason}):")
            print(prompt)
            print(f"{'─' * 60}")
            continue

        print(f"  Ref #{ref_num:3d} ({reason:40s}) ...", end=" ", flush=True)

        t0 = time.time()
        result = call_llm(prompt, model, base_url, api_key)
        elapsed = time.time() - t0

        if result is None:
            print(f"skipped ({elapsed:.0f}s)")
            continue

        if isinstance(result, dict):
            result_list = [result]
        elif isinstance(result, list):
            result_list = result
        else:
            print(f"skipped (unexpected type: {type(result).__name__})")
            continue

        # First element replaces the current ref
        if not result_list:
            # The model answering "[]" is its way of saying "this is not a
            # reference / nothing to reconstruct" (e.g. appendix prose or
            # table rows that leaked into the reference section). Record it
            # as a verdict so we stop retrying it and downstream steps can
            # skip it.
            ref["llm_parsing_refinement"] = {
                "corrected_fields": [],
                "reason": reason,
                "verdict": "not_a_reference",
                "llm_response": [],
                "model": model,
                "refined_at": datetime.now().isoformat(),
                "elapsed_seconds": round(elapsed, 1),
            }
            print(f"\u2713 marked not-a-reference ({elapsed:.0f}s)")
            continue
        if not isinstance(result_list[0], dict):
            print(f"skipped (non-object result: {result_list[0]!r:.60})")
            continue

        changed = _apply_fields(ref, result_list[0])
        ref["llm_parsing_refinement"] = {
            "corrected_fields": changed,
            "reason": reason,
            "llm_response": result_list[0],
            "model": model,
            "refined_at": datetime.now().isoformat(),
            "elapsed_seconds": round(elapsed, 1),
        }

        # Additional elements are inserted after the current ref
        extra = 0
        if len(result_list) > 1:
            for extra_fields in result_list[1:]:
                new_ref = _make_new_ref(extra_fields, style)
                new_ref["llm_parsing_refinement"] = {
                    "corrected_fields": [k for k in extra_fields if extra_fields[k] is not None],
                    "reason": "Split from concatenated ref",
                    "llm_response": extra_fields,
                    "model": model,
                    "refined_at": datetime.now().isoformat(),
                }
                refs.insert(idx + 1 + extra, new_ref)
                extra += 1
            total_extra += extra

        parts = []
        if changed:
            parts.append(f"fixed [{', '.join(changed)}]")
        if extra:
            parts.append(f"split into {1 + extra} refs")
        if not parts:
            parts.append("no changes")
        print(f"\u2713 {', '.join(parts)} ({elapsed:.0f}s)")

    if total_extra > 0:
        data["reference_count"] = len(refs)

    if not dry_run:
        n_corrected = sum(
            1 for r in refs
            if r.get("llm_parsing_refinement")
            and r["llm_parsing_refinement"].get("corrected_fields")
        )
        n_not_ref = sum(
            1 for r in refs
            if (r.get("llm_parsing_refinement") or {}).get("verdict")
            == "not_a_reference"
        )
        has_work = n_corrected > 0 or total_extra > 0 or n_not_ref > 0
        if has_work:
            data["parsing_refinement_summary"] = {
                "total_refs_original": len(refs) - total_extra,
                "total_refs_final": len(refs),
                "refined": n_corrected,
                "marked_not_a_reference": n_not_ref,
                "split_inserted": total_extra,
                "model": model,
                "completed_at": datetime.now().isoformat(),
            }
            input_path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"  \u2192 Updated {input_path.name}")
            print(f"  \u2192 {n_corrected} refs corrected, {n_not_ref} marked not-a-reference, "
                  f"{total_extra} refs split from concatenation")
        else:
            print(f"  \u2192 No changes to {input_path.name}")

    return data


def main():
    parser = argparse.ArgumentParser(
        description="Re-parse references using an LLM (supports splitting concatenated refs)"
    )
    parser.add_argument(
        "files", nargs="+",
        help="Parsed JSON file(s) from step 2 (scripts/2_parse_references.py)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print prompts without calling the API"
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        default=True,
        help="Skip refs that already have llm_parsing_refinement (default: true)",
    )
    parser.add_argument(
        "--no-skip-existing",
        action="store_false",
        dest="skip_existing",
        help="Re-process all refs even if already refined",
    )
    args = parser.parse_args()

    model = config_get("llm.model", "gpt-4o-mini")
    base_url = config_get("llm.base_url", "https://api.openai.com/v1")
    api_key = config_get("llm.api_key")

    if not api_key and not args.dry_run:
        print(
            "Error: no API key. Add llm.api_key to config.local.json "
            "or set LLM_API_KEY / OPENAI_API_KEY environment variable"
        )
        sys.exit(1)

    files = [Path(f) for f in args.files if f.endswith(".json")]
    if not files:
        print("Error: no .json files matched")
        sys.exit(1)

    for f in files:
        refine_parsing_file(
            f,
            model=model,
            base_url=base_url,
            api_key=api_key,
            dry_run=args.dry_run,
            skip_existing=args.skip_existing,
        )


if __name__ == "__main__":
    main()
