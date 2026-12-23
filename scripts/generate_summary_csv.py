#!/usr/bin/env python3
"""
Generate a CSV summary of all thesis assessment results.

Usage:
    PYTHONPATH="." python scripts/generate_summary_csv.py
    PYTHONPATH="." python scripts/generate_summary_csv.py -o results_summary.csv
"""
import argparse
import json
from pathlib import Path


def collect_results(assessment_dir="assessments"):
    """Read all assessment JSONs and return (rows, totals)."""
    rows = []
    totals = {"total": 0, "confirmed": 0, "hallucinated": 0,
              "suspicious": 0, "unverifiable": 0, "not_checked": 0,
              "not_a_reference": 0, "llm_refined": 0}

    for f in sorted(Path(assessment_dir).glob("*.assessment.json")):
        data = json.loads(f.read_text())
        name = f.stem.replace("_refs.lookup.assessment", "")
        refs = data.get("references", [])
        vc = data.get("verdict_counts", {})

        total = len(refs)
        c = vc.get("confirmed", 0)
        h = vc.get("hallucinated", 0)
        s = vc.get("suspicious", 0)
        u = vc.get("unverifiable", 0)
        n = vc.get("not_checked", 0)
        nar = vc.get("not_a_reference", 0)
        llm_count = sum(1 for r in refs if r.get("llm_refinement"))

        hpct = f"{round(h / total * 100, 1)}%" if total else "0.0%"
        spct = f"{round(s / total * 100, 1)}%" if total else "0.0%"

        rows.append((name, total, c, h, s, u, n, nar, llm_count, hpct, spct))

        totals["total"] += total
        totals["confirmed"] += c
        totals["hallucinated"] += h
        totals["suspicious"] += s
        totals["unverifiable"] += u
        totals["not_checked"] += n
        totals["not_a_reference"] += nar
        totals["llm_refined"] += llm_count

    return rows, totals


def write_csv(rows, totals, output_path):
    """Write CSV to output_path."""
    tp = totals["total"]
    hpct = f"{round(totals['hallucinated'] / tp * 100, 1)}%" if tp else "0.0%"
    spct = f"{round(totals['suspicious'] / tp * 100, 1)}%" if tp else "0.0%"

    with open(output_path, "w", newline="") as f:
        f.write("thesis,total,confirmed,hallucinated,suspicious,unverifiable,"
                "not_checked,not_a_reference,llm_refined,"
                "%hallucinated,%suspicious\n")
        for row in rows:
            f.write(",".join(str(v) for v in row) + "\n")
        f.write(f"TOTAL,{tp},{totals['confirmed']},{totals['hallucinated']},"
                f"{totals['suspicious']},{totals['unverifiable']},"
                f"{totals['not_checked']},{totals['not_a_reference']},"
                f"{totals['llm_refined']},{hpct},{spct}\n")

    print(f"Written {len(rows)} thesis rows + TOTAL to {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description="Generate CSV summary of thesis assessment results"
    )
    parser.add_argument("-o", "--output", default="results_summary.csv",
                        help="Output CSV path (default: results_summary.csv)")
    parser.add_argument("-d", "--assessment-dir", default="assessments",
                        help="Assessment JSON directory (default: assessments/)")
    args = parser.parse_args()

    rows, totals = collect_results(args.assessment_dir)
    write_csv(rows, totals, args.output)

    # Print a quick summary
    tp = totals["total"]
    print(f"\nSummary: {len(rows)} theses, {tp} total refs")
    print(f"  Confirmed:     {totals['confirmed']:5d} ({totals['confirmed']/tp*100:.1f}%)")
    print(f"  Hallucinated:  {totals['hallucinated']:5d} ({totals['hallucinated']/tp*100:.1f}%)")
    print(f"  Suspicious:    {totals['suspicious']:5d} ({totals['suspicious']/tp*100:.1f}%)")
    print(f"  Unverifiable:  {totals['unverifiable']:5d} ({totals['unverifiable']/tp*100:.1f}%)")
    print(f"  Not checked:   {totals['not_checked']:5d}")
    print(f"  Not a reference: {totals['not_a_reference']:4d}")
    print(f"  LLM refined:   {totals['llm_refined']:5d}")


if __name__ == "__main__":
    main()
