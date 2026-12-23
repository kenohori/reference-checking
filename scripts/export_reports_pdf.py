#!/usr/bin/env python3
"""Batch-convert all Markdown reports in reports/ to PDF.

Uses Pandoc with LuaLaTeX and precompiles a header that maps emoji Unicode
characters to the emoji package, which selects an installed platform emoji font.

Usage:
    # All reports in the reports/ directory
    python scripts/export_reports_pdf.py

    # A single report file
    python scripts/export_reports_pdf.py reports/example_thesis.md

    # All .md files in a given directory
    python scripts/export_reports_pdf.py reports/
"""
import subprocess
import sys
import tempfile
from pathlib import Path


def _unwrap_urls_in_code_spans(text):
    """Turn bare URLs inside `code spans` into markdown autolinks.

    Long URLs inside code spans become unbreakable \\texttt tokens in
    LaTeX and overflow the page margin; autolinks render as \\nolinkurl,
    which the url package can break at / . - _ etc. Code spans without
    URLs are left untouched.
    """
    import re

    def repl(m):
        content = m.group(1)
        if "http" not in content:
            return m.group(0)
        return re.sub(r"(https?://[^\s`]+)", r"<\1>", content)

    return re.sub(r"`([^`\n]+)`", repl, text)


def _convert_one(md_path, header):
    """Convert a single markdown file to PDF."""
    pdf_path = md_path.with_suffix(".pdf")
    text = md_path.read_text(encoding="utf-8")
    text = text.replace("\uFE0F", "")
    text = _unwrap_urls_in_code_spans(text)

    with tempfile.TemporaryDirectory(prefix="reference-checking-pdf-") as tmp_dir:
        tmp_md = Path(tmp_dir) / md_path.name
        tmp_md.write_text(text, encoding="utf-8")
        result = subprocess.run(
            [
                "pandoc", str(tmp_md), "--pdf-engine=lualatex",
                "--include-in-header", str(header),
                "-o", str(pdf_path),
            ],
            capture_output=True, text=True,
        )

    err_lines = [l for l in result.stderr.split("\n") if l and "Missing character" not in l]
    if err_lines:
        for l in err_lines:
            print(l, file=sys.stderr)
    if result.returncode == 0:
        print(f"✓ {pdf_path.name}")
    else:
        print(f"✗ {md_path.name} failed (return code {result.returncode})")
    return result.returncode == 0


def main():
    src_arg = sys.argv[1] if len(sys.argv) > 1 else "reports"
    src_path = Path(src_arg)
    header = Path(__file__).resolve().parent / "emoji_header.tex"
    success = True

    if src_path.is_file() and src_path.suffix == ".md":
        success = _convert_one(src_path, header)
    elif src_path.is_dir():
        for md_path in sorted(src_path.glob("*.md")):
            if not _convert_one(md_path, header):
                success = False
    else:
        print(f"Error: {src_arg} is not a .md file or a directory", file=sys.stderr)
        sys.exit(1)

    if not success:
        sys.exit(1)

    print(f"\nDone. PDFs in {src_path.resolve()}/" if src_path.is_dir()
          else f"\nDone. PDF at {src_path.with_suffix('.pdf').resolve()}")


if __name__ == "__main__":
    main()
