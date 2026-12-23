#!/usr/bin/env python3
"""
Generate one Markdown report per thesis with all references organized by category.

Usage:
    PYTHONPATH="." python scripts/generate_per_thesis_reports.py
    PYTHONPATH="." python scripts/generate_per_thesis_reports.py -o reports/
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.utils.ref_parser import _clean_urls  # noqa: E402  (shared URL cleaner)


def build_report(data, name=None):
    """Build a Markdown report string for one thesis."""
    if name is None:
        name = data.get("source", "Unknown").replace("_refs", "").replace(".txt", "")
    refs = data.get("references", [])
    assessments = data.get("assessments", [])
    vc = data.get("verdict_counts", {})

    total = len(refs)
    c = vc.get("confirmed", 0)
    h = vc.get("hallucinated", 0)
    s = vc.get("suspicious", 0)
    u = vc.get("unverifiable", 0)
    nc = vc.get("not_checked", 0)

    lines = []
    lines.append(f"# {name}")
    lines.append("")
    lines.append(f"Total references: **{total}**")
    lines.append("")
    lines.append("| Verdict | Count | % |")
    lines.append("|---------|------|---|")
    lines.append(f"| ✅ Confirmed | {c} | {c/total*100:.1f}% |" if total else "| ✅ Confirmed | 0 | 0.0% |")
    lines.append(f"| ❌ Hallucinated | {h} | {h/total*100:.1f}% |" if total else "| ❌ Hallucinated | 0 | 0.0% |")
    lines.append(f"| ⚠️ Suspicious | {s} | {s/total*100:.1f}% |" if total else "| ⚠️ Suspicious | 0 | 0.0% |")
    lines.append(f"| 🔗 Unverifiable | {u} | {u/total*100:.1f}% |" if total else "| 🔗 Unverifiable | 0 | 0.0% |")
    nar = vc.get("not_a_reference", 0)
    if nar:
        lines.append(f"| 🚫 Not a reference | {nar} | {nar/total*100:.1f}% |")
    if nc:
        lines.append(f"| ❓ Not checked | {nc} | {nc/total*100:.1f}% |")
    lines.append(f"| **LLM refined** | {sum(1 for r in refs if r.get('llm_refinement'))} | — |")
    lines.append("")

    # Organize refs by category
    categories = {
        "confirmed": [], "hallucinated": [],
        "suspicious": [], "unverifiable": [], "not_checked": [],
    }

    for i, (ref, asc) in enumerate(zip(refs, assessments)):
        verdict = asc.get("verdict", "unknown")
        llm = ref.get("llm_refinement") or {}
        categories.setdefault(verdict, []).append((i + 1, ref, asc, llm))

    verdict_labels = {
        "confirmed": "✅ Confirmed",
        "hallucinated": "❌ Hallucinated",
        "suspicious": "⚠️ Suspicious",
        "unverifiable": "🔗 Unverifiable (web/software)",
        "not_checked": "❓ Not Checked",
        "not_a_reference": "🚫 Not a Reference (leaked non-citation text)",
    }

    for cat in ["hallucinated", "suspicious", "unverifiable", "not_checked", "not_a_reference", "confirmed"]:
        items = categories.get(cat, [])
        if not items:
            continue
        label = verdict_labels.get(cat, cat)
        lines.append(f"## {label} ({len(items)})")
        lines.append("")

        for idx, ref, asc, llm in items:
            llm_v = (llm.get("verdict") or asc.get("verdict", "?")).upper()
            reasoning = (llm.get("reasoning") or asc.get("reason") or "")

            raw = _clean_urls(ref.get("raw", "N/A"))
            title = ref.get("title", "N/A")
            authors = ref.get("authors_raw", "N/A")
            year = ref.get("year") or "n.d."
            doi = ref.get("doi") or "—"
            best = (ref.get("lookup") or {}).get("best_match") or {}

            lookup_found = (ref.get("lookup") or {}).get("overall_found", "N/A")
            lookup_conf = (ref.get("lookup") or {}).get("overall_confidence", "N/A")
            ts = best.get("title_score", "N/A")
            aus = best.get("author_score", "N/A")
            yd = best.get("year_diff", "N/A")
            matched_title = best.get("matched_title", "N/A")
            matched_authors = best.get("matched_authors", "N/A")
            doi_resolved = best.get("doi_resolved", "N/A")

            lines.append(f"### #{idx} — {llm_v}")
            lines.append("")
            lines.append(f"- **Raw:** `{raw[:800]}{'...' if len(raw) > 800 else ''}`")
            lines.append(f"- **Title:** {title}")
            lines.append(f"- **Authors:** {authors}")
            doi_link = f"[{doi}](https://doi.org/{doi})" if doi and doi not in ("N/A", "—") else doi
            lines.append(f"- **Year:** {year}  |  **DOI:** {doi_link}")
            lines.append(f"- **API found:** {lookup_found}  |  **Confidence:** {lookup_conf}")
            lines.append(f"- **Title score:** {ts}  |  **Author score:** {aus}  |  **Year diff:** {yd}")
            if matched_title != "N/A":
                lines.append(f"- **Matched title:** {matched_title}")
            if matched_authors != "N/A" and matched_authors:
                auth_str = "; ".join(matched_authors) if isinstance(matched_authors, list) else str(matched_authors)
                lines.append(f"- **Matched authors:** {auth_str[:200]}")
            if doi_resolved != "N/A" and doi_resolved != doi:
                rd_link = f"[{doi_resolved}](https://doi.org/{doi_resolved})"
                lines.append(f"- **Resolved DOI:** {rd_link}")

            if reasoning:
                lines.append(f"- **Reasoning:** {reasoning}")

            lines.append("")

    lines.append("---")
    lines.append(f"*Generated by Reference Checking Pipeline*")
    lines.append("")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Generate one Markdown report per thesis"
    )
    parser.add_argument("-a", "--assessment-dir", default="assessments",
                        help="Assessment JSON directory (default: assessments/)")
    parser.add_argument("-o", "--output-dir", default="reports",
                        help="Output directory for reports (default: reports/)")
    parser.add_argument("--thesis", nargs="*",
                        help="Only process specific theses (by filename prefix)")
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(Path(args.assessment_dir).glob("*.assessment.json"))
    count = 0
    for f in files:
        name = f.stem.replace("_refs.lookup.assessment", "")

        # Filter by thesis name if requested
        if args.thesis:
            if not any(t.lower() in name.lower() for t in args.thesis):
                continue

        data = json.loads(f.read_text())
        report = build_report(data, name=name)

        safe_name = name.replace(" ", "_").replace("/", "_")
        out_path = out_dir / f"{safe_name}.md"
        out_path.write_text(report, encoding="utf-8")
        print(f"✓ {out_path.name}")
        count += 1

    print(f"\n{count} reports written to {out_dir}/")


if __name__ == "__main__":
    main()
