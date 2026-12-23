#!/usr/bin/env python3
"""
Generate an assessment report for a thesis based on reference lookup results.

Produces:
  1. Per-reference verdicts (confirmed / suspicious)
  2. A summary report highlighting suspicious references

Usage:
    python scripts/4_assess_references.py lookups/thesis_refs.lookup.json
    python scripts/4_assess_references.py lookups/*.lookup.json --output-dir assessments/
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from scripts.utils.ref_parser import STYLE_IEEE, STYLE_APA, STYLE_APA_INITIALS


def assess_thesis(lookup_path, output_dir=None, force=False):
    """Generate assessment for a single thesis."""
    data = json.loads(lookup_path.read_text(encoding="utf-8"))
    source_name = data.get("source", lookup_path.stem).replace("_refs", "")

    refs = data.get("references", [])
    summary = data.get("lookup_summary", {})

    # Build per-reference assessments
    assessments = []
    suspicious = []
    for i, ref in enumerate(refs):
        assessment = assess_reference(ref, i)
        assessments.append(assessment)
        if assessment["verdict"] == "suspicious":
            suspicious.append(assessment)

    # Build thesis-level report
    report = {
        "thesis": source_name,
        "generated": datetime.now().isoformat(),
        "total_refs": len(refs),
        "lookup_summary": summary,
        "verdict_counts": _count_verdicts(assessments),
        "suspicious_refs": len(suspicious),
        "references": refs,
        "assessments": assessments,
        "suspicious_list": [
            {
                "index": a["index"] + 1,
                "raw": a["raw"][:200],
                "verdict": a["verdict"],
                "reason": a["reason"],
            }
            for a in suspicious
        ],
        "red_flags": _find_red_flags(refs, assessments),
    }

    if output_dir is None:
        output_dir = lookup_path.parent
    else:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

    out_path = output_dir / f"{lookup_path.stem}.assessment.json"
    _write_assessment(out_path, report, force)

    _print_summary(report, out_path)
    return report


def _write_assessment(out_path, report, force):
    if out_path.exists() and not force:
        print(f"→ {out_path.name} exists (use --force to overwrite)")
        return
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def _is_placeholder_author(authors_raw):
    """Check if the author string looks like a placeholder or generic entry."""
    if not authors_raw:
        return True
    a = authors_raw.strip().lower()
    placeholders = [
        "anonymous", "authors of that article", "unknown", "tbd",
        "to be determined", "n/a", "not specified", "placeholder",
    ]
    return any(p == a or a.startswith(p) for p in placeholders)


def assess_reference(ref, index):
    """
    Assess a single reference based on its lookup results.

    Returns a dict with verdict and supporting reasoning.
    """
    raw = ref.get("raw", "")
    lookup = ref.get("lookup", {})
    best = lookup.get("best_match") or {}
    lookups = lookup.get("lookups", [])

    found = lookup.get("overall_found", False)
    confidence = lookup.get("overall_confidence", "low")

    title = ref.get("title")
    year = ref.get("year")
    authors_raw = ref.get("authors_raw")

    reasons = []
    verdict = "unknown"

    is_placeholder = _is_placeholder_author(authors_raw)
    implausible_flags = _check_implausible(ref)

    if is_placeholder:
        reasons.append(f"Placeholder author: '{authors_raw}'")

    if (ref.get("llm_parsing_refinement") or {}).get("verdict") == "not_a_reference":
        verdict = "not_a_reference"
        reasons.append("LLM parse refinement judged this not to be a reference "
                       "(body/appendix text that leaked into the reference section)")
    elif not lookup.get("lookups"):
        verdict = "not_checked"
        reasons.append("No API lookups performed")
        if is_placeholder:
            verdict = "suspicious"
    elif is_placeholder:
        verdict = "suspicious"
        if found:
            reasons.append("API returned results but author is a placeholder")
        else:
            reasons.append("Not found and author is a placeholder")

    elif found and confidence == "high":
        verdict = "confirmed"
        reasons.append("Found with high confidence")

        title_score = best.get("title_score", 1.0)
        year_diff = best.get("year_diff", 0)
        author_match = best.get("author_match", True)

        if title_score < 0.7:
            reasons.append(f"Title differs (score: {title_score})")
            verdict = "suspicious"
        if not author_match:
            reasons.append("Author mismatch (first author or majority of authors not found)")
            verdict = "suspicious"
        if year_diff > 1:
            reasons.append(f"Year differs (diff: {year_diff})")

    elif found and confidence == "medium":
        title_score = best.get("title_score", 1.0)
        year_diff = best.get("year_diff", 0)
        author_match = best.get("author_match", True)

        mismatches = 0
        if title_score < 0.7:
            reasons.append(f"Title differs (score: {title_score})")
            mismatches += 1
        if not author_match:
            reasons.append("Author mismatch (first author or majority of authors not found)")
            mismatches += 1
        if year_diff > 1:
            reasons.append(f"Year differs (diff: {year_diff})")

        if mismatches >= 2:
            verdict = "suspicious"
            reasons.append("Multiple mismatches with matched record")
        elif mismatches == 1:
            verdict = "suspicious"
            reasons.append("Found with medium confidence but with mismatches")
        else:
            verdict = "confirmed"
            reasons.append("Found with medium confidence, all fields match")

    elif found and confidence == "low":
        verdict = "suspicious"
        reasons.append("Found but with low confidence match")

    elif found:
        verdict = "suspicious"
        reasons.append(f"Found but with unrecognised confidence: '{confidence}'")

    else:
        # Not found
        if implausible_flags:
            verdict = "suspicious"
            reasons.extend(implausible_flags)
        else:
            # Has a URL → likely a webpage/software, not suspicious
            raw = ref.get("raw", "")
            if _has_url(raw):
                verdict = "unverifiable"
                reasons.append("Not found in APIs but has a URL — likely a web/software reference")
            else:
                verdict = "suspicious"
                reasons.append("Not found in CrossRef or Semantic Scholar")

    # Additional plausibility checks
    if year and year > datetime.now().year + 1:
        reasons.append(f"Year {year} is in the future")
        if verdict != "suspicious":
            verdict = "suspicious"

    if title and len(title) < 10:
        reasons.append(f"Very short title ({len(title)} chars)")
        if verdict != "suspicious":
            verdict = "suspicious"

    return {
        "index": index,
        "raw": raw,
        "verdict": verdict,
        "reason": "; ".join(reasons),
        "title": title,
        "year": year,
        "authors_raw": authors_raw,
        "doi": ref.get("doi"),
        "lookup_found": found,
        "lookup_confidence": confidence,
        "matched_title": best.get("matched_title"),
        "title_score": best.get("title_score"),
        "title_similar": best.get("title_match"),
        "author_score": best.get("author_score"),
        "author_match": best.get("author_match"),
        "year_diff": best.get("year_diff"),
        "year_match": best.get("year_match"),
    }


def _has_url(raw):
    """Check if raw text contains a URL, including spaced extraction artifacts."""
    if not raw:
        return False
    return bool(re.search(r'https?\s*:\s*/\s*/\s*', raw, re.IGNORECASE))


def _check_implausible(ref):
    """Check if a reference looks inherently implausible (hallucination heuristics)."""
    flags = []
    raw = (ref.get("raw") or "").lower()
    title = (ref.get("title") or "").lower()

    # Missing key metadata
    if not ref.get("year"):
        flags.append("Missing publication year")

    # Suspicious patterns in raw text
    if "..." in title or "[journal name]" in raw:
        flags.append("Contains placeholder text (..., [journal name])")

    if not ref.get("venue") and not ref.get("doi") and not ref.get("url"):
        if not _has_url(raw):
            flags.append("No venue, DOI, or URL available")

    return flags


def _find_red_flags(refs, assessments):
    """Identify thesis-level red flags."""
    flags = []

    verdicts = _count_verdicts(assessments)
    total = len(refs)

    if total == 0:
        flags.append("No references found")
        return flags

    suspicious = verdicts.get("suspicious", 0)
    unverifiable = verdicts.get("unverifiable", 0)

    if suspicious > 0:
        flags.append(
            f"{suspicious}/{total} references are suspicious "
            f"({suspicious / total * 100:.0f}%)"
        )

    if unverifiable > 0:
        flags.append(
            f"{unverifiable}/{total} references are web/software refs "
            f"unverifiable via APIs"
        )

    # Check for suspicious clusters (same author with multiple suspicious refs)
    author_counts = {}
    for a in assessments:
        if a["verdict"] == "suspicious" and a.get("authors_raw"):
            author_counts.setdefault(a["authors_raw"], 0)
            author_counts[a["authors_raw"]] += 1
    for author, count in sorted(author_counts.items(), key=lambda x: -x[1]):
        if count >= 2:
            flags.append(
                f"Author '{author[:50]}' has {count} suspicious references"
            )

    # Check page number / count anomalies
    with_doi = sum(1 for r in refs if r.get("doi"))
    with_url = sum(1 for r in refs if r.get("url"))
    if with_doi == 0 and with_url == 0:
        flags.append("No references have DOIs or URLs (all may be unverifiable)")

    return flags


def _count_verdicts(assessments):
    counts = {}
    for a in assessments:
        v = a.get("verdict", "unknown")
        counts[v] = counts.get(v, 0) + 1
    return counts


def _print_summary(report, out_path):
    """Print a concise summary."""
    vc = report["verdict_counts"]
    total = report["total_refs"]
    suspicious = report["suspicious_refs"]
    flags = report.get("red_flags", [])

    print(f"✓ {Path(out_path).name}")
    print(
        f"  Verdicts: {vc.get('confirmed', 0)} confirmed, "
        f"{vc.get('suspicious', 0)} suspicious, "
        f"{vc.get('unverifiable', 0)} unverifiable"
    )
    if suspicious:
        print(f"  ⚠ {suspicious}/{total} references flagged as problematic")
    for flag in flags:
        print(f"  ! {flag}")


def main():
    parser = argparse.ArgumentParser(
        description="Generate assessment report for thesis references"
    )
    parser.add_argument("files", nargs="+", help="Lookup result JSON file(s)")
    parser.add_argument("--output-dir", "-d", help="Output directory for assessments")
    parser.add_argument(
        "--force", "-f", action="store_true", help="Overwrite existing assessment files"
    )
    args = parser.parse_args()

    files = [Path(f) for f in args.files]

    for f in files:
        assess_thesis(f, output_dir=args.output_dir, force=args.force)


if __name__ == "__main__":
    main()
