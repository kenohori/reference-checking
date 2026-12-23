#!/usr/bin/env python3
"""
Look up parsed references against CrossRef and Semantic Scholar APIs.

Usage:
    python scripts/3_lookup_references.py extracted/thesis_refs.json
    python scripts/3_lookup_references.py extracted/*.json --output-dir lookups/
    python scripts/3_lookup_references.py extracted/thesis_refs.json --limit 5 --delay 0.5
"""

import argparse
import concurrent.futures
import json
import sys
import threading
import time
from pathlib import Path

from scripts.utils.lookups import lookup_reference, lookup_batch, set_ss_api_key
from scripts.utils.config import get as config_get


_print_lock = threading.Lock()


def _print(*args, **kwargs):
    """Thread-safe print."""
    with _print_lock:
        print(*args, **kwargs)


def lookup_file(input_path, output_path=None, limit=None, delay=1.0, force=False):
    """Look up all references in a parsed JSON file."""
    if output_path is None:
        output_path = input_path.with_suffix(".lookup.json")

    if output_path.exists() and not force:
        _print(f"→ {output_path.name} exists (use --force to overwrite)")
        return json.loads(output_path.read_text(encoding="utf-8"))

    data = json.loads(input_path.read_text(encoding="utf-8"))
    refs = data.get("references", [])

    # Refs the LLM parse refinement (step 2b) judged not to be references
    # (leaked appendix/body text) are skipped — no API calls for prose.
    def _is_not_a_reference(r):
        return (r.get("llm_parsing_refinement") or {}).get("verdict") == "not_a_reference"

    n_skipped = sum(1 for r in refs if _is_not_a_reference(r))
    to_lookup = [r for r in refs if not _is_not_a_reference(r)]

    if limit:
        to_lookup = to_lookup[:limit]

    _print(f"Looking up {len(to_lookup)} references from {input_path.name}"
           + (f" ({n_skipped} skipped as not-a-reference)" if n_skipped else "")
           + " ...")

    start = time.time()
    results = lookup_batch(to_lookup, delay=delay)
    elapsed = time.time() - start

    # Attach lookup results back to each reference
    for i, lookup_result in results:
        to_lookup[i]["lookup"] = lookup_result

    data["references"] = refs
    data["lookup_summary"] = _summarize_lookups(results, elapsed)
    data["lookup_complete"] = limit is None or limit >= len(refs)

    output_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    summary = data["lookup_summary"]
    _print(
        f"  Found: {summary['found']} / {summary['total']} "
        f"({summary['pct_found']:.0f}%)  |  "
        f"High conf: {summary['high_confidence']}  |  "
        f"Time: {summary['elapsed_seconds']:.0f}s"
    )
    if summary.get("errors"):
        _print(f"  Errors: {summary['errors']}")

    return data


def _summarize_lookups(results, elapsed=0):
    """Build a summary dict from lookup results."""
    total = len(results)
    found = sum(1 for _, r in results if r.get("overall_found"))
    high_conf = sum(
        1 for _, r in results if r.get("overall_confidence") == "high"
    )
    errors = sum(
        1
        for _, r in results
        if any(
            lu.get("result", {}).get("error")
            for lu in r.get("lookups", [])
        )
    )
    return {
        "total": total,
        "found": found,
        "pct_found": (found / total * 100) if total else 0,
        "high_confidence": high_conf,
        "errors": errors,
        "elapsed_seconds": round(elapsed, 1),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Look up parsed references via CrossRef / Semantic Scholar"
    )
    parser.add_argument("files", nargs="+", help="Parsed reference JSON file(s)")
    parser.add_argument(
        "--output-dir", "-d", help="Output directory for lookup results"
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Only look up the first N references (for testing)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay in seconds between lookups (default: 1.0)",
    )
    parser.add_argument(
        "--force", "-f", action="store_true", help="Overwrite existing lookup results"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of theses to process in parallel (default: 1)",
    )
    args = parser.parse_args()

    ss_key = config_get("semantic_scholar.api_key")
    if ss_key:
        set_ss_api_key(ss_key)

    files = [Path(f) for f in args.files]

    if args.workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = []
            for f in files:
                if args.output_dir:
                    out_dir = Path(args.output_dir)
                    out_dir.mkdir(parents=True, exist_ok=True)
                    out_path = out_dir / f"{f.stem}.lookup.json"
                else:
                    out_path = f.with_suffix(".lookup.json")
                futures.append(
                    executor.submit(lookup_file, f, out_path, args.limit, args.delay, args.force)
                )
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception as e:
                    _print(f"Worker failed: {e}")
    else:
        for f in files:
            if args.output_dir:
                out_dir = Path(args.output_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / f"{f.stem}.lookup.json"
            else:
                out_path = f.with_suffix(".lookup.json")
            lookup_file(f, out_path, limit=args.limit, delay=args.delay, force=args.force)


if __name__ == "__main__":
    main()
