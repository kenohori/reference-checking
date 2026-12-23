#!/usr/bin/env python3
"""
Parse an extracted reference text file into structured JSON.

Usage:
    python scripts/2_parse_references.py refs.txt
    python scripts/2_parse_references.py refs.txt --output refs.json
    python scripts/2_parse_references.py extracted/*.txt --output-dir parsed/
"""

import argparse
import json
import sys
from pathlib import Path

from scripts.utils.ref_parser import (
    detect_style,
    parse_all,
    split_references,
    STYLE_IEEE,
    STYLE_APA,
    STYLE_APA_INITIALS,
    STYLE_UNKNOWN,
)


def describe_style(style):
    labels = {
        STYLE_IEEE: "IEEE numbered",
        STYLE_APA: "Author-date (Last, F.)",
        STYLE_APA_INITIALS: "Author-date (F. Last)",
        STYLE_UNKNOWN: "Unknown",
    }
    return labels.get(style, style)


def parse_reference_file(input_path, output_path=None, force=False):
    """Parse an extracted reference text file into structured JSON."""
    if output_path is None:
        output_path = input_path.with_suffix(".json")

    if output_path.exists() and not force:
        print(f"→ {output_path.name} exists (use --force to overwrite)")
        return json.loads(output_path.read_text(encoding="utf-8"))

    text = input_path.read_text(encoding="utf-8")

    style = detect_style(text)
    refs = parse_all(text, style)

    result = {
        "source": input_path.name,
        "style": style,
        "style_label": describe_style(style),
        "reference_count": len(refs),
        "references": refs,
        "summary": {
            "with_doi": sum(1 for r in refs if r.get("doi")),
            "with_url": sum(1 for r in refs if r.get("url")),
            "with_year": sum(1 for r in refs if r.get("year")),
            "with_venue": sum(1 for r in refs if r.get("venue")),
            "by_type": _count_by(refs, "ref_type"),
        },
    }

    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"✓ {input_path.name} → {output_path.name}")
    print(f"  Style: {result['style_label']}  |  Refs: {result['reference_count']}")
    print(f"  DOI: {result['summary']['with_doi']}  URL: {result['summary']['with_url']}  "
          f"Year: {result['summary']['with_year']}  Venue: {result['summary']['with_venue']}")
    if result["summary"]["by_type"]:
        print(f"  Types: {result['summary']['by_type']}")

    return result


def _count_by(items, key):
    counts = {}
    for item in items:
        v = item.get(key, "none")
        counts[v] = counts.get(v, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1]))


def main():
    parser = argparse.ArgumentParser(description="Parse extracted references into structured JSON")
    parser.add_argument("files", nargs="+", help="Extracted reference text file(s)")
    parser.add_argument("--output", "-o", help="Output file (single-file mode only)")
    parser.add_argument("--output-dir", "-d", help="Output directory (multi-file mode)")
    parser.add_argument("--force", "-f", action="store_true", help="Overwrite existing output files")
    parser.add_argument("--show", "-s", action="store_true", help="Print parsed refs to stdout")
    args = parser.parse_args()

    files = [Path(f) for f in args.files]

    if len(files) == 1 and args.output:
        result = parse_reference_file(files[0], Path(args.output), force=args.force)
        if args.show:
            print("\nParsed references:")
            print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.output_dir:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in files:
            out_path = out_dir / f"{f.stem}.json"
            parse_reference_file(f, out_path, force=args.force)
    else:
        for f in files:
            out_path = f.with_suffix(".json")
            parse_reference_file(f, out_path, force=args.force)


if __name__ == "__main__":
    main()
