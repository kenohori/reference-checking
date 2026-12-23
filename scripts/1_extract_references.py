#!/usr/bin/env python3
"""
Extract the reference/bibliography section from a thesis PDF.

Uses pdftotext (poppler) for text extraction with layout preservation,
which gives much better results than pdfplumber for reference detection.

Usage:
    python scripts/1_extract_references.py thesis.pdf
    python scripts/1_extract_references.py thesis.pdf --output refs.txt
    python scripts/1_extract_references.py theses/*.pdf --output-dir extracted/
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

_REF_HEADERS = re.compile(
    r"^(?:[A-Za-z]\)\s+)?"  # lettered list-item prefix ("j) Bibliografía inicial")
    r"(?:(?:REFERENCES?|References?|BIBLIOGRAPHY|Bibliography|BIBLIOGRAF[ÍI]A|Bibliograf[íi]a"
    r"|REFERENCIAS?|Referencias?|SOURCES?|Sources?|Literature|Literatuur|Resources"
    r"|References?\s+[Ll]ist|REFERENCE\s+LIST)(?:\s+(?:inicial|complementaria))?"
    r"|[A-Z]\s+(?:REFERENCES?|References?|BIBLIOGRAPHY|Bibliography)"
    r")\s*:?\s*$"
)

# Zero-width format characters pdftotext sometimes inserts; they break
# header matching ("​References​" must still match _REF_HEADERS).
_ZW_TABLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\ufeff"), None)


def _strip_zw(text):
    """Remove zero-width format characters from extracted text."""
    return text.translate(_ZW_TABLE)

# Word-style margin line numbers: "353   Reference" -> "Reference"
_MARGIN_LINE_NUM = re.compile(r"^(\d{1,4})\s{2,}")

_NEXT_SECTION = re.compile(
    r"^(?!.*https?://)(?:Appendi\w+|APPENDIX|Acknowledgements|ACKNOWLEDGEMENTS"
    r"|Acknowledgment|ACKNOWLEDGMENT|List of Figures|List of Tables"
    r"|Curriculum Vitae|Glossary|Index"
    r"|(?-i:CONTACTS)\s*$"  # FIG paper template: contact block after the reference list
    r"|(?-i:BIOGRAPHY)\s*$|(?-i:BIOGRAPHICAL\s+NOTES)\s*$"  # FIG paper template: author bios
    r"|Chapter\b(?!\s+(?:REFERENCES?|BIBLIOGRAPHY))"  # not "Chapter REFERENCES" page headers inside the refs chapter
    r"|\d{1,3}\s+Chapter\b(?!\s+(?:REFERENCES?|BIBLIOGRAPHY))"  # Running header "62   Chapter 4"
    r"|[A-Z]\.?\s+(?:Data|Introduction|Background|Method|Related|Experimental|Results?|Discussion|Conclusion|Future|Declaration|Reproducibility|Glossary|Datasets|Entities|Software|Vocabulary|Appendix|References|Bibliography)"
    r"|[A-Z]\.\d+\.?\s+\S"  # Appendix subsection: "A.1. SOLWEIG and ..."
    r"|(?-i:^[A-Z]$)"  # Lone letter divider line (appendix "A" on its own line)
    r"|[A-Z]\s{2,}[A-Z]"  # Single letter + 2+ spaces + word (appendix heading style)
    r"|(?:Figure|Table)\s+[A-Z]?\d"  # Figure/table captions (appendix pages)
    r"|(?-i:\d{1,2}\.\d+(?:\.\d+)*\s+[A-Z])"  # Numbered sections (e.g. "4.1. Expanding"); case-sensitive so "18. https://..." ref tails don't match
    r"|(?-i:\d{1,2}\.\s+[A-Z])"  # Integer-numbered sections (e.g. "4. Conclusion")
    r"|(?-i:Secci[óo]n|SECCI[ÓO]N)\s+[IVXLCDM]+\b"  # Spanish section heading ("Sección II. ...")
    r"|(?:Abstract|Introduction|Background|Related\s+Work"
    r"|Methods?|Experimental|Results?|Discussion|Conclusion"
    r"|Future\s+Work|Limitations?|Acknowledgments?|Declaration)\s*$)",
    re.IGNORECASE,
)

# Long top-level headings that are unmistakable section breaks even beyond
# the 60-char gate in find_ref_section() (proposal/letter-style documents:
# "Sección II. Currículum institucional: portafolio del equipo consultor").
# Case-sensitive so a mid-sentence wrapped line ("... la sección II. De los
# derechos ...") never triggers a break.
_HARD_SECTION_BREAK = re.compile(r"^(?-i:Secci[óo]n|SECCI[ÓO]N)\s+[IVXLCDM]+\b")


def extract_text_pdftotext(pdf_path):
    """Extract text using pdftotext -layout for best space/indentation preservation."""
    result = subprocess.run(
        ["pdftotext", "-layout", str(pdf_path), "-"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed on {pdf_path}: {result.stderr}")
    return result.stdout


def extract_text_fallback(pdf_path):
    """Fallback using pdfplumber when pdftotext is not available."""
    import pdfplumber
    text_parts = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            t = page.extract_text()
            if t:
                text_parts.append(t)
    return "\n".join(text_parts)


def _strip_margin_line_numbers(text):
    """Remove Word-style margin line numbers ("353   Reference" -> "Reference").

    Word zero-pads line numbers to a fixed width and renders them in the
    margin followed by a fixed gap before the true text column, so the
    number band occupies the same number of columns on every numbered line.
    Exactly that band is removed, preserving the document's own indentation
    (ref starts at column 0, hanging-indent continuations stay indented).

    Only applied when the document clearly uses margin numbers (>=20% of
    non-blank lines start with a bare number followed by 2+ spaces);
    normal documents are returned unchanged.
    """
    lines = text.split("\n")
    non_blank = [line for line in lines if line.strip()]
    if not non_blank:
        return text
    numbered = [m for line in non_blank if (m := _MARGIN_LINE_NUM.match(line))]
    if len(numbered) < len(non_blank) * 0.2:
        return text
    # Word pads all line numbers to the width of the largest number; the
    # modal digit count is therefore the true field width.
    widths = [len(m.group(1)) for m in numbered]
    num_width = max(set(widths), key=widths.count)
    chop = num_width + 3  # number field + gap before the true text column
    out = []
    for line in lines:
        if _MARGIN_LINE_NUM.match(line) and len(line) >= chop \
                and set(line[:chop]) <= set("0123456789 "):
            line = line[chop:]
        out.append(line)
    return "\n".join(out)


def clean_text(text):
    """Remove form feeds, normalise line endings, strip page numbers."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\f", "\n")
    text = _strip_margin_line_numbers(text)
    lines = text.split("\n")
    cleaned = []
    for line in lines:
        stripped = line.strip()
        # Remove standalone page numbers (short numeric/roman lines)
        if re.match(r"^\d{1,4}\s*$", stripped) and len(stripped) <= 4:
            continue
        if re.match(r"^(?:ii?|iii?|iv|v|vi|vii|viii|ix|x)\s*$", stripped, re.IGNORECASE):
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


_LOOKS_LIKE_REF_START = re.compile(
    r"^(?:"
    r"\[\d+\]"
    r"|[A-Z][^\W\d_]+,\s"                          # Last, F. (short names like "He,")
    r"|[A-Z]\.\s+[A-Z][^\W\d_]"                    # F. Last
    r"|[A-Z][A-Za-z0-9-]+\s+[A-Z][^\W\d_]"         # Firstname Lastname
    r"|[A-Z][A-Za-z0-9-]+\s+[A-Z]\.\s+[A-Z][^\W\d_]"  # Firstname M. Lastname
    r"|[A-Z][A-Za-z0-9-]+\s+\([12]"                 # Name (year
    r"|[A-Z]{2,}\s*[,\(]"                           # Multi-caps ORG followed by comma or (year
    r"|[A-Z][A-Za-z0-9-]+\s+&\s+"                   # Name & Partners
    r")"
)


def _extract_two_column_via_split(pdf_path):
    """
    Two-column reference extraction using pdftotext -layout with
    per-line column splitting for both the first and subsequent ref pages.

    Page with the ref header: right column only (left column is discussion).
    Subsequent pages: both columns are references — lines are split at the
    column gap and collected into left and right blocks separately,
    preserving indentation within each column.
    """
    import subprocess

    raw = subprocess.run(
        ["pdftotext", "-layout", str(pdf_path), "-"],
        capture_output=True, text=True, check=False,
    ).stdout
    pages = _strip_zw(raw).split("\f")

    def clean_page_text(text):
        t = text.replace("\r\n", "\n").replace("\r", "\n")
        out = []
        for line in t.split("\n"):
            stripped = line.strip()
            if re.match(r"^\d{1,4}\s*$", stripped) and len(stripped) <= 4:
                continue
            if re.match(r"^(?:ii?|iii?|iv|v|vi|vii|viii|ix|x)\s*$", stripped, re.IGNORECASE):
                continue
            out.append(line)
        return "\n".join(out)

    def extract_right_column(line, boundary):
        """Extract right-column content from a line, preserving indent."""
        if boundary and len(line) > boundary:
            return line[boundary:]
        leading = len(line) - len(line.lstrip())
        if leading >= 40:
            return line
        return None

    COLUMN_GAP = re.compile(r'\s{5,}')

    def split_page_columns(lines):
        """
        Split a two-column page's lines into left and right blocks.
        Returns (left_block, right_block) where each is a list of lines
        preserving indentation within its column.
        """
        # Find column boundary from dual-column lines on this page
        starts = []
        for line in lines:
            for m in COLUMN_GAP.finditer(line):
                before = line[:m.start()].strip()
                after = line[m.end():].strip()
                if before and after:
                    starts.append(m.end())
                    break
        if not starts:
            return None, None
        starts.sort()
        boundary = starts[len(starts) // 2]  # median

        left_lines = []
        right_lines = []
        for line in lines:
            m = COLUMN_GAP.search(line)
            if m and line[:m.start()].strip():
                # Dual-column line: content on both sides of the gap
                left = line[:m.start()].rstrip()
                right = line[m.end():]
                if left.strip():
                    left_lines.append(left)
                if right.strip():
                    right_lines.append(right)
            else:
                # Single-column: check which side
                leading = len(line) - len(line.lstrip())
                if leading >= 40:
                    right_lines.append(line)
                elif line.strip():
                    left_lines.append(line)

        return left_lines, right_lines

    ref_parts = []
    header_page_done = False

    for pi, page_text in enumerate(pages):
        page_text = clean_page_text(page_text)
        page_lines = page_text.split("\n")

        header_on_page = None
        for i, line in enumerate(page_lines):
            if re.search(r'\s{10,}(?:[A-Z]\s+)?(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography|SOURCES|Sources)\s*:?\s*$', line):
                header_on_page = i
                break

        if header_on_page is not None and not header_page_done:
            # First ref page: right column only
            boundary = _find_column_boundary(page_lines[header_on_page:])
            header_raw = page_lines[header_on_page]
            hm = re.search(r'(REFERENCES|References|BIBLIOGRAPHY|Bibliography|SOURCES|Sources)\s*:?\s*$', header_raw)
            header_line = hm.group(1).strip() if hm else header_raw.strip()

            right_lines = []
            for line in page_lines[header_on_page + 1:]:
                right = extract_right_column(line, boundary)
                if right is not None:
                    right_lines.append(right)
            if right_lines:
                ref_parts.append("\n".join([header_line] + right_lines))
            header_page_done = True

        elif header_page_done:
            # Subsequent pages: both columns are refs
            left_block, right_block = split_page_columns(page_lines)
            if left_block:
                ref_parts.append("\n".join(left_block))
            if right_block:
                ref_parts.append("\n".join(right_block))

    if not ref_parts:
        return None

    # Normalize indentation: ref starts → indent 0, continuations → indent 4
    # within each block independently.
    normalized_blocks = []
    for block in ref_parts:
        lines = block.split("\n")
        if not lines:
            continue
        # Find minimum indent on this page
        indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
        min_indent = min(indents) if indents else 0
        normalized = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                normalized.append("")
            elif _LOOKS_LIKE_REF_START.match(stripped):
                normalized.append(stripped)
            else:
                # Keep relative indent from the column's baseline
                rel_indent = max(0, (len(line) - len(line.lstrip())) - min_indent)
                normalized.append(" " * max(4, rel_indent) + stripped)
        normalized_blocks.append("\n".join(normalized))

    return "\n\n".join(normalized_blocks)


_COLUMN_GAP = re.compile(r'\s{5,}')
_STRADDLE_THRESHOLD = 0.25


def _page_straddle_ratio(page_lines):
    """Fraction of non-blank lines with content on both sides of a
    5+ space gap that sits within ±3 chars of the page's median gap
    position. Genuine two-column pages score high (most wrapped lines
    have text in both columns); single-column pages score near zero
    because mid-line gaps (URL breaks, table whitespace) land at
    inconsistent positions."""
    starts = []
    for line in page_lines:
        for m in _COLUMN_GAP.finditer(line):
            if line[:m.start()].strip() and line[m.end():].strip():
                starts.append(m.end())
                break
    if not starts:
        return 0.0
    starts.sort()
    boundary = starts[len(starts) // 2]
    nonblank = [l for l in page_lines if l.strip()]
    straddle = sum(
        1 for line in nonblank
        if (m := _COLUMN_GAP.search(line))
        and line[:m.start()].strip() and line[m.end():].strip()
        and abs(m.end() - boundary) <= 3
    )
    return straddle / len(nonblank)


def _ref_pages_look_two_column(pdf_path):
    """True only if pages around a right-aligned reference header have
    genuine two-column body content. Guards against single-column
    theses whose right-aligned 'References' chapter title matches the
    header-shape check and would otherwise trigger a duplicate,
    scrambled second extraction."""
    import subprocess

    raw = subprocess.run(
        ["pdftotext", "-layout", str(pdf_path), "-"],
        capture_output=True, text=True, check=False,
    ).stdout
    pages = _strip_zw(raw).split("\f")
    header_re = re.compile(
        r'\s{10,}(?:[A-Z]\s+)?(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography|SOURCES|Sources)\s*:?\s*$'
    )
    header_pages = [pi for pi, page in enumerate(pages)
                    if any(header_re.search(l) for l in page.split("\n"))]
    candidates = {pi + off for pi in header_pages for off in (0, 1, 2)}
    for pi in sorted(candidates):
        if pi >= len(pages):
            continue
        if _page_straddle_ratio(pages[pi].split("\n")) >= _STRADDLE_THRESHOLD:
            return True
    return False


def _find_column_boundary(lines):
    """
    Dynamically determine the horizontal position where the right
    column starts on a two-column page.  Scans lines for content on
    both sides of a gap (5+ spaces), records the right-column start
    position for each, and returns the 20th percentile.
    Returns None if no dual-column lines are found.
    """
    starts = []
    for line in lines:
        # Find gaps of 5+ spaces
        for m in re.finditer(r'\s{5,}', line):
            before = line[:m.start()].strip()
            after = line[m.end():].strip()
            if before and after:
                starts.append(m.end())
                break
    if not starts:
        return None
    starts.sort()
    # Use 20th percentile to find the earliest consistent column edge
    idx = max(0, len(starts) // 5)
    return starts[idx]


def find_ref_section(text):
    """
    Find all reference/bibliography sections in the full text.

    Some theses have a single full bibliography at the end; others have
    per-chapter reference lists. This function extracts ALL sections that
    match a reference header and concatenates them, giving the complete
    reference list regardless of the thesis structure.
    """
    lines = text.split("\n")

    # Find ALL reference section header positions
    header_indices = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if _REF_HEADERS.match(stripped):
            header_indices.append(i)

    if not header_indices:
        return None

    # Extract each section bounded by NEXT_SECTION or another reference header
    all_ref_lines = []
    for idx, start in enumerate(header_indices):
        ref_end = len(lines)
        for i in range(start + 1, len(lines)):
            stripped = lines[i].strip()
            if not stripped:
                continue
            if _REF_HEADERS.match(stripped) and i in header_indices:
                ref_end = i
                break
            # Match both the raw line and the whitespace-collapsed form:
            # collapsing merges two-column header pairs into one line
            # ("4. Closing discussion      5. Reproducibility"), while the
            # raw form keeps the "letter + 2+ spaces" heading style.
            collapsed = re.sub(r"\s{2,}", " ", stripped)
            if ((_NEXT_SECTION.match(collapsed) and len(collapsed) < 60)
                    or (_NEXT_SECTION.match(stripped) and len(stripped) < 60)
                    or (_HARD_SECTION_BREAK.match(stripped) and len(stripped) < 100)):
                ref_end = i
                break

        if ref_end > start + 5:
            # Section has meaningful content beyond just the header + 1-2 artifact lines
            section_lines = lines[start:ref_end]
            if all_ref_lines:
                all_ref_lines.append("")
            all_ref_lines.extend(section_lines)

    if not all_ref_lines:
        return None

    ref_text = "\n".join(all_ref_lines)
    return ref_text


def extract_references(pdf_path, output_path=None, force=False):
    """Extract the reference section from a thesis PDF."""
    pdf_path = Path(pdf_path)

    if output_path is None:
        output_path = pdf_path.with_suffix(".txt")

    if output_path.exists() and not force:
        print(f"→ {output_path.name} exists (use --force to overwrite)")
        return output_path.read_text(encoding="utf-8")

    try:
        text = extract_text_pdftotext(pdf_path)
    except (FileNotFoundError, RuntimeError):
        text = extract_text_fallback(pdf_path)

    text = _strip_zw(text)
    text = clean_text(text)
    result = find_ref_section(text)

    # Check for two-column reference headers (right-column "References"
    # with 10+ spaces of leading whitespace). These are missed by
    # find_ref_section() because the line starts with left-column text.
    has_two_col_headers = bool(re.search(
        r'\s{10,}(?:[A-Z]\s+)?(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography|SOURCES|Sources)\s*:?\s*$',
        text, re.MULTILINE
    ))

    if has_two_col_headers and _ref_pages_look_two_column(pdf_path):
        print(f"  ↻ Also extracting two-column reference pages for {pdf_path.name}...")
        two_col_text = _extract_two_column_via_split(pdf_path)
        if two_col_text:
            two_col_result = find_ref_section(two_col_text)
            if two_col_result:
                if result is None:
                    result = two_col_result
                else:
                    # Merge: standard extraction gets line-starting headers;
                    # two-column extraction gets right-column headers on
                    # different pages. Concatenate both sections.
                    result = result.rstrip() + "\n\n" + two_col_result.lstrip()

    if result is None:
        print(f"⚠  No reference section found in {pdf_path.name}")
        return None

    ref_text = result

    output_path.write_text(ref_text, encoding="utf-8")
    line_count = len(ref_text.split("\n"))
    print(f"✓ {pdf_path.name} → {output_path.name}  ({len(ref_text)} chars, {line_count} lines)")
    return ref_text


def main():
    parser = argparse.ArgumentParser(description="Extract references from a thesis PDF")
    parser.add_argument("pdfs", nargs="+", help="PDF file(s) to process")
    parser.add_argument("--output", "-o", help="Output file (single-PDF mode only)")
    parser.add_argument("--output-dir", "-d", help="Output directory (multi-PDF mode)")
    parser.add_argument("--force", "-f", action="store_true", help="Overwrite existing output files")
    args = parser.parse_args()

    pdfs = [Path(p) for p in args.pdfs]

    if len(pdfs) == 1 and args.output:
        extract_references(pdfs[0], Path(args.output), force=args.force)
    elif args.output_dir:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for pdf in pdfs:
            out_path = out_dir / f"{pdf.stem}_refs.txt"
            extract_references(pdf, out_path, force=args.force)
    else:
        for pdf in pdfs:
            extract_references(pdf, force=args.force)


if __name__ == "__main__":
    main()
