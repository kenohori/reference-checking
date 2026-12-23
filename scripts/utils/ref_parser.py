import re

STYLE_IEEE = "ieee"
STYLE_APA = "apa"
STYLE_APA_INITIALS = "apa_initials"
STYLE_UNKNOWN = "unknown"

# ── style detection ─────────────────────────────────────────────────────────

_IEEE_RE = re.compile(r"^\[\d+\]")
_APA_RE = re.compile(r"^[A-Z][^\W\d_-]+(?:-+[^\W\d_-]+)*\s?,\s")
_APA_INIT_RE = re.compile(r"^[A-Z]\.\s+[A-Z][^\W\d_]")
_APA_LAST_INIT_RE = re.compile(r"^[A-Z][^\W\d_-]+(?:-+[^\W\d_-]+)*\s+[A-Z]{1,3}\.?(?:\s|,|and|\()")


def detect_style(text):
    """Detect the dominant reference formatting style from raw text."""
    lines = [l.strip() for l in text.split("\n") if l.strip() and len(l.strip()) > 10]
    if not lines:
        return STYLE_APA

    scores = {STYLE_IEEE: 0, STYLE_APA: 0, STYLE_APA_INITIALS: 0}
    sample = lines[:40]

    for line in sample:
        if _IEEE_RE.match(line):
            scores[STYLE_IEEE] += 1
        if _APA_RE.match(line):
            scores[STYLE_APA] += 1
        if _APA_INIT_RE.match(line) or _APA_LAST_INIT_RE.match(line):
            scores[STYLE_APA_INITIALS] += 1

    best = max(scores, key=scores.get)
    return best if scores[best] >= max(2, len(sample) * 0.15) else STYLE_APA


# ── reference splitting ─────────────────────────────────────────────────────

_REF_START = re.compile(
    r"^(\[\d+\]"
    r"|[A-Z][^\W\d_-]{2,}(?:-+[^\W\d_-]+)*,\s"
    r"|[A-Z]\.\s+[A-Z][^\W\d_])"
)


def split_references(text, style=None):
    """
    Split concatenated reference text into individual references.

    Handles pdftotext -layout output where continuation lines are indented.
    Falls back to blank-line separation and pattern matching.
    """
    if style is None:
        style = detect_style(text)

    if style == STYLE_IEEE:
        return _split_ieee(text)

    return _split_author_date(text)


def _split_ieee(text):
    """Split IEEE-style: references start with [N]."""
    refs = []
    current = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        # Skip section headers (e.g. "Bibliography", "Colophon") so they don't
        # leak into adjacent references as continuation text.
        if _HEADER_RE.match(stripped):
            if current:
                refs.append(" ".join(current))
                current = []
            continue
        if _IEEE_RE.match(stripped):
            if current:
                refs.append(" ".join(current))
            current = [stripped]
        elif current:
            current.append(stripped)
    if current:
        refs.append(" ".join(current))
    return refs


_HEADER_RE = re.compile(r"^(?:[A-Za-z]\)\s+)?(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography"
                        r"|BIBLIOGRAF[ÍI]A|Bibliograf[íi]a|REFERENCIAS?|Referencias?|Colophon"
                        r"|A\s+Declaration\s+of\s+AI/?LLM\s+usage"
                        r"|B\s+Reproducibility\s+self-assessment"
                        r"|This\s+document\s+was\s+typeset\b"
                        r"|.*\bP[áa]ginas?\s+\d+\s+de\s+\d+"  # Spanish page footer ("RFP9207195 · Página 12 de 31")
                        r"|.*\bPages?\s+\d+\s+of\s+\d+)")  # English page footer


def _strip_zero_width(s):
    """Remove zero-width and Unicode format control characters."""
    return re.sub(r'[\u200b\u200c\u200d\u200e\u200f\ufeff]', '', s)


def _merge_pass(refs, should_merge):
    """Greedily join adjacent refs while should_merge(current, next) holds.

    None entries are hard barriers: they block merging and are dropped from
    the output.
    """
    merged = []
    i = 0
    n = len(refs)
    while i < n:
        ref = refs[i]
        if ref is None:
            i += 1
            continue
        combined = ref
        i += 1
        while i < n and refs[i] is not None and should_merge(combined, refs[i]):
            combined += " " + refs[i]
            i += 1
        merged.append(combined)
    return merged


def _merge_and_filter(para_refs):
    """Merge and filter refs from a single paragraph."""
    merged = _merge_pass(para_refs, _should_merge_with_next)
    return [r for r in merged if len(r) > 30 and _looks_like_ref_start(r)]


# Leading bullet glyphs of Word/Docs list items (Symbol-font private-use
# characters included), followed by optional spacing.
_BULLET_RE = re.compile(r"^[\u2022\u2023\u25e6\u25aa\u25cf\u25cb\u00b7\u2219\ue000-\uf8ff]\s*")


def _split_author_date(text):
    """
    Split author-date style references.

    Uses blank-line paragraphs to isolate the reference section from
    post-ref content (appendices, declarations, colophons). Within each
    paragraph, header lines are filtered and indentation-based splitting
    is applied:
    - First line of each reference starts at column 0 (no indent).
    - Continuation lines are indented (have leading whitespace).
    """
    lines = text.split("\n")

    # Group lines into paragraphs separated by blank lines
    paras = _paragraphs(lines)

    # Double-spaced documents (common in Word exports) put a blank line
    # between every visual line, so paragraph boundaries carry no meaning.
    # A paragraph whose lines are ALL indented is a hanging-indent
    # continuation of the previous paragraph — re-attach it there and let
    # the indent-based splitting below do the work.
    attached = []
    for para in paras:
        body = [l for l in para if l.strip()
                and not _HEADER_RE.match(l.strip())]
        if (body and attached
                and all(len(l) - len(l.lstrip()) > 0 for l in body)):
            attached[-1].extend(para)
        else:
            attached.append(para)
    paras = attached

    para_refs_all = []
    for para in paras:
        # Remove header lines from within the paragraph
        body = [l for l in para if not _HEADER_RE.match(l.strip())]
        if not body:
            # Header-only paragraph (e.g. "References" between per-chapter
            # sections): barrier so references are never merged across a
            # section boundary.
            if para:
                para_refs_all.append(None)
            continue

        clean = []
        for line in body:
            stripped = line.strip()
            if not stripped:
                continue
            stripped = _strip_zero_width(stripped)
            # Bullet-list references ("• Smith, J. (2020). ..."): drop the
            # bullet glyph and remember it — bulleted items are list entries,
            # so the split below starts a new reference for each. \ue000-\uf8ff
            # covers Symbol-font bullets pdftotext extracts as private-use
            # characters (e.g. \uf0b7).
            had_bullet = bool(_BULLET_RE.match(stripped))
            stripped = _BULLET_RE.sub("", stripped)
            indent = len(line) - len(line.lstrip())
            clean.append((stripped, indent, had_bullet))

        if not clean:
            continue

        current = []
        prev_indent = clean[0][1]

        raw = []
        for stripped, indent, had_bullet in clean:
            is_new = False
            if indent == 0 and _looks_like_ref_start(stripped):
                is_new = True
            elif indent < prev_indent and _looks_like_ref_start(stripped):
                is_new = True
            elif had_bullet and _looks_like_ref_start(stripped):
                # Word/Docs bullet list: consecutive items sit at the same
                # indent, so only the bullet marker marks the entry boundary
                is_new = True

            if is_new and current:
                raw.append(" ".join(current))
                current = [stripped]
            elif is_new:
                current = [stripped]
            else:
                current.append(stripped)
            prev_indent = indent

        if current:
            raw.append(" ".join(current))

        # Merge only; filtering is deferred so continuation paragraphs that
        # don't match a ref-start pattern (page ranges, bare URLs) survive
        # to be re-joined with their parent across the paragraph break.
        para_refs_all.extend(_merge_pass(raw, _should_merge_with_next))

    # Cross-paragraph merge: some PDFs hard-wrap a flush-left reference list
    # with blank lines inside a single entry (wrapped author lists, page
    # ranges, "Retrieved from" + URL), splitting one reference across
    # paragraphs. Re-join those fragments conservatively, then filter.
    merged = _merge_pass(para_refs_all, _should_merge_across_break)
    return [r for r in merged if len(r) > 30 and _looks_like_ref_start(r)]


def _should_merge_with_next(current, next_ref):
    """Check if next_ref should be merged into current."""
    next_stripped = next_ref.strip()
    current_stripped = current.strip()

    # A current ref that looks complete (ends with '.', has its own year,
    # and has a URL/DOI) should not be merged with anything.
    current_complete = (
        current_stripped.rstrip().endswith('.')
        and _YEAR_RE.search(current_stripped)
        and _URL_HINT_RE.search(current_stripped)
    )

    # Case 1: Next ref is just an author-list tail (ends with comma)
    # combined with an author-name + year start.
    if not current_complete and _ends_with_author_tail(current):
        next_start = next_ref.split()[:3] if next_ref else []
        next_text = " ".join(next_start) if len(next_start) >= 3 else ""
        if re.search(r"^[A-Z][^\W\d_]+,\s+[A-Z]", next_text) and _YEAR_RE.search(next_ref):
            return True

    if current_complete:
        return False

    # Case 2: Next ref doesn't look like a standalone ref start
    # (no author pattern, just venue/continuation text)
    if not _looks_like_ref_start(next_stripped):
        return True

    # Case 3: Next ref is suspiciously short (< 70 chars) and has no year
    # (likely a venue/pages continuation line)
    if len(next_stripped) < 70 and not _YEAR_RE.search(next_stripped):
        return True

    # Case 4: Current ref is suspiciously short (< 80 chars) and next ref
    # has no ref-start pattern (e.g. "ECOSTRESS Collection...")
    if len(current_stripped) < 80 and not _looks_like_ref_start(next_stripped):
        return True

    # Case 5: Next ref has no year AND is short (< 120 chars), likely a
    # continuation fragment even if it looks like a ref start.
    if not _YEAR_RE.search(next_stripped) and len(next_stripped) < 120:
        return True

    # Case 6: Current ref doesn't end with a period (incomplete sentence),
    # has a year, and has no URL/DOI — it is a fragment that was split
    # because its continuation line falsely matched a ref-start pattern
    # (e.g. "Simple Regularized 3D Models" matching "Firstname Lastname").
    if not current_stripped.rstrip().endswith('.') and _YEAR_RE.search(current_stripped) and not _URL_HINT_RE.search(current_stripped):
        return True

    return False


def _ends_with_author_tail(text):
    """Check if text ends with an author-list tail (e.g. 'Wang, X.,' or ', & Jones, M.')."""
    stripped = text.rstrip()
    if re.search(r",\s*$", stripped):
        return True
    if re.search(r"&\s+[A-Z][^\W\d_]+,\s*$", stripped):
        return True
    return False


_CONNECTIVE_END_RE = re.compile(r"\b(?:and|&|In|of|the|for|with|from)\s*$")


def _should_merge_across_break(current, next_ref):
    """Conservative merge check for refs split by a spurious blank line.

    Only merges when `current` obviously cannot end a complete reference
    (trailing connective, colon, unclosed parenthesis, or author-list tail).
    Never merges once `current` already carries a URL and `next_ref` is a
    strong author-year start of its own — that pair is two real references
    with a garbled URL blob in between.
    """
    cur = current.rstrip()
    if not (_YEAR_RE.search(cur) or _looks_like_ref_start(cur)):
        return False

    nxt = next_ref.lstrip()
    if _URL_HINT_RE.search(cur) and _looks_like_ref_start(nxt) and _YEAR_RE.search(nxt):
        return False
    # Numbered section/appendix heading leaked after the refs: never a
    # continuation (e.g. "3.3. Case 3: ...", "4. Discussion").
    if re.match(r"^\d+\.\d", nxt) or re.match(r"^\d+\.\s+\D", nxt):
        return False

    if _CONNECTIVE_END_RE.search(cur):
        return True
    if cur.endswith(":") or cur.endswith(";"):
        return True
    if cur.count("(") > cur.count(")"):
        return True
    if nxt.startswith("("):
        return True
    # Author-list tail: a yearless current is a pure wrapped author list; a
    # yearless next is continuation text (pages, publisher, URL). When both
    # carry years, current is a complete reference whose tail was truncated
    # and next is a new reference — do not merge.
    if _ends_with_author_tail(cur) and (not _YEAR_RE.search(cur) or not _YEAR_RE.search(nxt)):
        return True
    # Current cut off mid-entry (no final period, no URL) followed by a
    # yearless continuation (publisher/URL tail).
    if (not cur.endswith(".")
            and not _URL_HINT_RE.search(cur)
            and _YEAR_RE.search(cur)
            and not _YEAR_RE.search(nxt)):
        return True
    # Venue/DOI tail: "…Title. Journal of X, 13(3). https://doi.org/…" split
    # after the title-ending period — a yearless URL tail belongs to a
    # yearless-URL current rather than starting a new reference. The tail
    # must not look like a reference of its own: no "Lastname, F." author
    # start, and not lowercase text (junk such as "able at https://…").
    if (_YEAR_RE.search(cur)
            and not _URL_HINT_RE.search(cur)
            and not _YEAR_RE.search(nxt)
            and _URL_HINT_RE.search(nxt)
            and not re.match(r"^[a-z]", nxt)
            and not re.match(r"^\[\d+\]", nxt)
            and not re.match(r"^[A-Z][^\W\d_]+,", nxt)):
        return True
    return False


# Multi-word organization name: capitalized words optionally joined by
# lowercase particles ("Consejo de Europa (2010)", "Comité de los Derechos
# del Niño (2009)", "Consejo Económico y Social de las Naciones Unidas (2005)").
# Character classes are Unicode-aware: org names regularly contain accented
# letters ("Niño", "Económico") outside the ASCII range.
_ORG_NAME = (r"^[A-ZÁÉÍÓÚÜÑ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9-]+"
             r"(?:\s+(?:(?:de|del|la|las|los|y|e|of|the|and|der|den|di|da|dos|du)\s+)*"
             r"[A-ZÁÉÍÓÚÜÑ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9-]*)*")


def _looks_like_ref_start(text):
    """Check if text looks like the start of a reference."""
    return bool(
        _IEEE_RE.match(text)
        or _APA_RE.match(text)
        or _APA_INIT_RE.match(text)
        or _APA_LAST_INIT_RE.match(text)
        or re.match(r"^\d[A-Za-z]", text)  # numeric start (e.g. "3D geoinformation")
        or re.match(r"^\d{1,3}[\.\)]\s+\S", text)  # numbered reference list ("1. Author...", "1) Author...")
        or re.match(r"^(?:van|de|der|den|dos|du|del|di|da|das|do|von)\s+[A-Z][a-zA-Z'\u2019\-]", text)  # lowercase surname prefix ("van Capel, A., ...")
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+(?:de|del|den|der|di|dos|du|la|le|van|von|y)\s+[A-Z][A-Za-z0-9-]*(?:-[A-Z][A-Za-z0-9-]*)*,\s*[A-Z]", text)  # surname with particle ("Ruiz de Alegria-Arzaburu, A., ...")
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+[A-Z][^\W\d_]", text)  # "Firstname Lastname" (allow hyphens/digits in first word)
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+[A-Z]\.\s+[A-Z][^\W\d_]", text)  # "Firstname M. Lastname" (allow hyphens/digits)
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+\([12]", text)  # "Name (2023" organization refs (allow hyphens/digits)
        or re.match(r"^[A-Z]{2,}\s*\(", text)  # acronym + year (e.g. "FEMA (2017", "RVO (2023")
        or re.match(r"^[A-Z]{2,}\s+[A-Z][^\W\d_]", text)  # multi-caps org (e.g. "TU Delft")
        or re.match(r"^[A-Z][A-Za-z0-9-]+\.\w+\s+\(", text)  # name with dot (e.g. "Bodemdata.nl (n.d.)")
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+&\s+", text)  # "Geonovum & Partners" (allow hyphens)
        or re.match(r"^[A-Z][A-Za-z0-9-]+\s+['\u2018\u2019\u201b]", text)  # "Word 'Word" (allow hyphens)
        or re.match(r"^[A-Z]{2,}\s+\d+(?:-\d+)*[:.]", text)  # standard numbers, incl. parts ("ISO 19107:2019", "ISO 16739-1:2024")
        or re.match(r"^[\u2013\u2014–—]", text)  # em dash start (e.g. "– (2026). Bomen...")
        or re.match(_ORG_NAME + r"\.?\s*\(n\.d\.", text)  # "CloudCompare (n.d.)", "Copaan. (n.d.)" (optional period before paren)
        or re.match(_ORG_NAME + r"\.?\s*\(\d", text)  # "UN-Habitat UNHSP (2024)", "Comité de los Derechos del Niño (2009)" (optional period before paren)
        or re.match(r"^(?:[A-Z]\.\s+){2,}[A-Z][^\W\d_]", text)  # several initials ("T. R. H. Holmes, ...", "J. A. Voogt and ...")
        or re.match(r"^[A-Z]{2,}[A-Za-z0-9]*\.\s+[A-Z]", text)  # all-caps org + sentence ("CRAIG. Clermont-cournon ...")
        or re.match(r"^[A-Z]{2,}[/&][A-Z0-9]", text)  # acronym with slash ("NASA/JPL ECOSTRESS. ...")
        or re.match(r"^(?:Ley|Código|Constitución)\s+(?:General|Orgánica|Federal|Nacional|Política|de|del)", text)  # Spanish legal instruments ("Ley General de...", "Código Nacional de...", "Constitución Política de...")
    )


def _paragraphs(lines):
    """Split lines into paragraphs separated by blank lines."""
    paras, current = [], []
    for line in lines:
        if not line.strip():
            if current:
                paras.append(current)
                current = []
        else:
            current.append(line)
    if current:
        paras.append(current)
    return paras


# ── single-reference parsing ────────────────────────────────────────────────

_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})[a-z]?(?!\.\d{2,})(?!-\d{3,})\b")
# Stricter variant: a year must not be glued to a digit/dot/slash, which is
# how years appear inside DOIs and page ranges ("10.7480/iphs.2016.5.1786").
_YEAR_STRICT_RE = re.compile(r"(?<![\d./])\b((?:19|20)\d{2})[a-z]?(?!\.\d{2,})(?!-\d{3,})\b")
# URL/DOI hint, tolerant of the "https : / /" and "https: //" spacing that
# pdftotext introduces — used by the merge guards, where a spaced URL must
# still count as "this reference carries a URL".
_URL_HINT_RE = re.compile(r"(https?\s*:\s*/{1,2}|10\.\d)")
_DOI_RE = re.compile(r"(10\.\d{4,}/(?:[^\s,;()\]]+|\([^\s,;)]*\))+)")
_URL_RE = re.compile(r"(https?://\S+)")
_QUOTES = re.compile(r"[\u201c\u201d\"]|\u2018")

# Shared venue markers used by APA parsing to find where a reference title ends
# and the venue/metadata portion begins. These match anywhere in the text.
_VENUE_MARKERS = [
    r"\bIn\b",
    r"\b(?:Journal|Proceedings|Transactions|Letters?|Annals"
    r"|Advances|International|Conference|Workshop|Bulletin|Archives"
    r"|ISPRS|IEEE|ACM|Springer|Elsevier"
    r"|Remote\s+Sensing|Forests?|Energies"
    r"|Sustainable\s+Cities|Urban\s+Forestry|Landscape"
    r"|Photogrammetric|Geo-Information|Environmental|Ecological"
    r"|Computational|Mathematical|Machine|Neural|Pattern"
    r"|Geoscience|Geophysical|Geomatica|Geoinformatica|Geosciences"
    r"|Cartographica|Cartography|Geographical"
    r"|Simulation|Computer|Automation|Building|Heliyon"
    r"|KSCE|VLDB|Endowment|Developments|Sensors"
    r"|Graphics|Forum|Practice|Theory|Environment\b"
    r"|ISSN|ISBN|doi\b|https?://)",
]

# For IEEE refs, only match venue markers after a sentence boundary (period +
# whitespace) to avoid truncating titles that contain marker-like words
# (e.g. "Neural" in "NeRF: Representing Scenes as Neural Radiance Fields").
_IEEE_VENUE_MARKERS = [
    r"(?<=\.\s)In\b",
    r"(?<=\.\s)(?:Journal|Proceedings|Transactions|Letters?|Annals"
    r"|Advances|International|Conference|Workshop|Bulletin|Archives"
    r"|ISPRS|IEEE|ACM|Springer|Elsevier"
    r"|Remote\s+Sensing|Forests?|Energies"
    r"|Sustainable\s+Cities|Urban\s+Forestry|Landscape"
    r"|Photogrammetric|Geo-Information|Environmental|Ecological"
    r"|Computational|Mathematical|Machine|Neural|Pattern"
    r"|Geoscience|Geophysical|Geomatica|Geoinformatica"
    r"|Cartographica|Cartography|Geographical"
    r"|ISSN|ISBN|doi\b|https?://)",
]


def parse_reference(text, style=None):
    """Parse a single reference string into a structured dict."""
    if style is None:
        style = detect_style(text)

    tr = _normalize(text)
    result = {
        "raw": text,
        "authors_raw": None,
        "year": None,
        "title": None,
        "venue": None,
        "volume": None,
        "issue": None,
        "pages": None,
        "doi": _DOI_RE.search(tr).group(1).rstrip('.') if _DOI_RE.search(tr) else None,
        "url": _URL_RE.search(tr).group(1) if _URL_RE.search(tr) else None,
        "publisher": None,
        "ref_type": None,
        "style": style,
    }

    years = _YEAR_RE.findall(tr)
    if years:
        result["year"] = int(years[0])

    if style == STYLE_IEEE:
        _parse_ieee(tr, result)
    elif style in (STYLE_APA, STYLE_APA_INITIALS):
        _parse_apa(tr, result, initials_first=(style == STYLE_APA_INITIALS))
    else:
        _parse_apa(tr, result)

    return result


def _clean_urls(text):
    """Remove PDF extraction artifacts (spaces) from within URLs."""
    if not text:
        return text
    text = re.sub(r'(https?)\s*:\s*/\s*/\s*', r'\1://', text)
    # Iteratively merge space-separated tokens that look like URL path segments.
    # Require continuation to start with a letter or digit (not a period or
    # uppercase word, which would indicate a sentence boundary or access-date).
    for _ in range(10):
        new_text = re.sub(
            r'(https?://[\w./~%:-]+)\s+([a-z0-9][\w./~%:-]*[/.][\w./~%:-]*)', r'\1\2', text
        )
        if new_text == text:
            break
        text = new_text
    return text


def _normalize(text):
    """Light normalisation."""
    t = text.replace("\n", " ")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\u2013|\u2014", "-", t)
    # Remove PDF line-break hyphenation artifacts: "Au- tomation" → "Automation"
    t = re.sub(r"(\w)-\s+(\w)", r"\1\2", t)
    # Remove soft hyphens (U+00AD, e.g. "triangula\u00ad tions" → "triangulations")
    t = re.sub(r"\u00ad\s*", "", t)
    t = _clean_urls(t)
    return t.strip()


def _strip_marker(text):
    """Remove leading IEEE marker like [1] or [12]."""
    return _IEEE_RE.sub("", text, count=1).strip()


def _clean_title_tail(title, year=None):
    """Strip extraction tails from titles: URLs, "url:", trailing
    "(cited on page N)" back-references, and a trailing bare year
    (only when it matches the already-captured publication year)."""
    if not title:
        return title
    url_m = re.search(r"\s+(?:url:\s*)?https?://\S*", title, re.IGNORECASE)
    if url_m:
        title = title[: url_m.start()]
    title = re.sub(r"\s*\((?:cited on|cited in)\b[^)]*\)\s*\.?\s*$", "", title, flags=re.IGNORECASE)
    if year:
        title = re.sub(r"[.,;]?\s*" + str(year) + r"[a-z]?\s*\.?\s*$", "", title)
    return title.strip(" .,") or None


def _parse_ieee(tr, result):
    """Parse IEEE-style reference: [N] Authors. "Title". In: Venue ..."""
    tr = _strip_marker(tr)

    # Determine text after the title for venue/volume extraction
    tr_after_title = ""

    # Find title between any quote pair (ASCII or Unicode)
    quote_m = _QUOTES.search(tr)
    if quote_m:
        open_q = quote_m.group()
        close_q = "\u201d" if open_q == "\u201c" else ("\u2019" if open_q == "\u2018" else open_q)
        end_q = tr.find(close_q, quote_m.end())
        if end_q != -1:
            result["title"] = tr[quote_m.end() : end_q].strip()
            result["authors_raw"] = tr[: quote_m.start()].strip().rstrip("., ")
            tr_after_title = tr[end_q + 1 :]
        else:
            result["title"] = tr[quote_m.end() :].strip()
            result["authors_raw"] = tr[: quote_m.start()].strip().rstrip("., ")
    else:
        # No quotes found: use year in parens as anchor to split authors from rest
        year_paren_m = re.search(r'\((\d{4})\)\.?\s*', tr)
        if year_paren_m:
            result["authors_raw"] = tr[:year_paren_m.start()].strip().rstrip("., ")
            after_year = tr[year_paren_m.end():].lstrip(". ")
            if after_year:
                result["title"] = _extract_title(after_year, _IEEE_VENUE_MARKERS)
                if result["title"]:
                    # Determine text after the title; clean leading ". " artifacts
                    title_pos = after_year.find(result["title"])
                    if title_pos != -1:
                        tr_after_title = after_year[title_pos + len(result["title"]):].lstrip(". ")
                    else:
                        tr_after_title = after_year
                else:
                    result["title"] = after_year
                    tr_after_title = ""
        else:
            # Fallback: split at first period preceded by lowercase (old approach)
            m = re.search(r'(?<=[a-z])\.\s', tr)
            if m:
                result["authors_raw"] = tr[:m.start()].strip().rstrip("., ")
                rest = tr[m.end():]
                in_m = re.search(r"\bIn:\s", rest)
                if in_m:
                    result["title"] = rest[: in_m.start()].strip().rstrip("., ")
                    tr_after_title = rest[in_m.start():]
                else:
                    # Sentence boundary, or a bare year / "(YYYY)" tail
                    # (unquoted-title refs ending ". 2023 (cited on page N).")
                    title_end = re.search(r"[.?!]\s+(?:[A-Z]|\(?\d{4}[a-z]?\b|$)", rest)
                    if title_end:
                        result["title"] = rest[: title_end.start() + 1].strip()
                        tr_after_title = rest[title_end.start() + 1:]
                    else:
                        result["title"] = rest
            else:
                result["authors_raw"] = tr

    # Venue from "In:" after title. Terminates at vol/pages/doi/url markers,
    # a parenthesised year "(2013)", or a biblatex back-reference "(cited on
    # page N)" — otherwise these tails get swallowed into the venue.
    if tr_after_title:
        in_m = re.search(
            r"\bIn:\s*(.+?)(?:\s*[,.]\s*(?:pp|vol|doi|url|https)"
            r"|\s*\(\d{4}[a-z]?\)"
            r"|\s*\(cited on\b"
            r"|\s*$)",
            tr_after_title, re.IGNORECASE
        )
        if in_m:
            result["venue"] = in_m.group(1).strip().rstrip(",")

        # Also try to extract venue from first journal-like name in the remaining text
        if not result.get("venue"):
            ve = _extract_title(tr_after_title.strip(), _IEEE_VENUE_MARKERS)
            if ve and len(ve) > 5 and not re.match(
                r"^(?:doi|https?|arXiv|ISSN|ISBN)\b", ve, re.IGNORECASE
            ):
                result["venue"] = ve

    # Volume / issue / pages — search only the text after title to avoid
    # picking up year digits as volume. If nothing remains after title,
    # skip volume extraction entirely.
    if tr_after_title:
        vol_pat = re.compile(
            r"(?:(?:vol|volume)\s*)?"
            r"(?P<vol>\d+)(?!\.\d{4,})(?!\d)"
            r"\s*(?:[.(](?P<issue>[^).]+)[.)])?\s*"
            r"(?:[:,.])?\s*"
            r"(?:pp?\.?\s*)?(?P<pages>[\d\u2013\u2014\-–—]+(?:\s*[-–—]\s*[\d]+)?)",
            re.IGNORECASE,
        )
        vol_m = vol_pat.search(tr_after_title)
        if vol_m:
            result["volume"] = vol_m.group("vol")
            if vol_m.lastgroup and vol_m.group("issue"):
                result["issue"] = vol_m.group("issue")
            if vol_m.group("pages") and vol_m.group("pages") != vol_m.group("vol"):
                result["pages"] = vol_m.group("pages")

    result["title"] = _clean_title_tail(result.get("title"), result.get("year"))

    _infer_type_from_markers(tr, result)


def _pick_year_match(tr):
    """Return the year match to use as the publication year.

    Default is the first year in the reference. For year-at-end styles
    ("Authors. Title. Venue, 12(3):45-67, 2024.") a year inside the title or
    the page range can come first, so when nothing but bibliographic
    metadata (DOI/URL/ISSN/pages/punctuation) follows the LAST year, that
    last year is the publication year.

    Years glued to a digit, dot or slash are skipped: they belong to a DOI or
    a page range ("10.7480/iphs.2016.5.1786"), not to the citation.
    """
    matches = list(_YEAR_STRICT_RE.finditer(tr))
    if not matches:
        matches = list(_YEAR_RE.finditer(tr))
    if not matches:
        return None
    # Author-date reference with a parenthesised year ("Author (2019). Title")
    # — that year is the citation's own, never a page number or venue year.
    paren = re.search(r"\((?:19|20)\d{2}[a-z]?(?:,[^)]*)?\)", tr)
    if paren:
        for m in matches:
            if paren.start() < m.start() < paren.end():
                return m
    if len(matches) > 1:
        last = matches[-1]
        tail = tr[last.end():]
        head = tr[: last.start()]
        # The year must sit at the end of the citation ("Venue, 12(3):45-67,
        # 2024.") — a year after "December" or inside parentheses is an
        # access date or a title fragment, not the publication year.
        at_end = bool(re.search(r",\s*(?:\d{1,2}\s*)?$", head)) and not tail.lstrip().startswith(")")
        if at_end:
            tail = re.sub(r"(?i)\b(?:doi|https?://|www\.)\S*", "", tail)
            tail = re.sub(r"(?i)\b(?:ISSN|ISBN)\S*", "", tail)
            tail = re.sub(r"10\.\d{4,}/\S+", "", tail)
            if not re.sub(r"[\s.,;:()\[\]-]+", "", tail):
                return last
    return matches[0]


def _parse_no_year(tr, result):
    """Parse a reference that carries "n.d." instead of a publication year.

    Handles the same "Authors. Title. Venue, n.d." shape as year-at-end
    references (datasets, catalogues, web documentation), which would
    otherwise produce an entirely empty record.
    """
    if not re.search(r"\bn\.\s?d\.", tr, re.I):
        return
    m = re.search(r"(?<!\b[A-Z])\.\s+([A-Za-z][\w'\-]*(?:[\s.,:;!?]|$))", tr)
    if not m:
        return
    authors = tr[: m.start()].strip().rstrip("., ")
    rest = tr[m.start(1):].strip().rstrip("., ")
    if len(authors) < 3 or len(rest) < 5:
        return
    result["authors_raw"] = authors
    result["title"], venue_rest = _split_title_venue(rest)
    if venue_rest:
        result["venue"] = _extract_venue_after_title(venue_rest)
    result["year"] = None
    _infer_type_from_markers(tr, result)


def _parse_apa(tr, result, initials_first=False):
    """Parse author-date style references."""
    year_m = _pick_year_match(tr)
    if not year_m:
        # No publication year at all: dataset / web references cite "n.d.".
        _parse_no_year(tr, result)
        return

    result["year"] = int(year_m.group(1))

    before_year = tr[: year_m.start()].strip().rstrip(".,( ")
    result["authors_raw"] = before_year

    after_year = tr[year_m.end():].strip().lstrip(".,) ")

    # Format "Authors. Title. Venue, vol(issue):pages, YEAR." (year at the
    # end, e.g. biblatex author-year): the publication metadata sits before
    # the year, so nothing useful follows it. The title fallback below splits
    # before_year into authors | title | venue instead of returning
    # title + venue as one string.
    venue_rest = ""

    # Title: everything between year and the first known venue/journal marker
    if after_year:
        result["title"] = _extract_title(after_year, _VENUE_MARKERS)
    if result["title"] is None and before_year:
        # Title extraction from after_year failed (e.g., ISSN/DOI consumed it all).
        # Fall back: title is embedded in before_year after the author block.
        # Find the first period that ends an author's surname (not preceded by an uppercase initial)
        # and is followed by Title text (uppercase word).
        m = re.search(r"(?<![A-Z])\.\s+(\d*[\u201c\u201d\u2018\u2019\'\"]?[A-Za-z][\w\'\-]*(?:[\s.,:;!?]|$))", before_year)
        if m:
            candidate = before_year[m.start(1):].strip().rstrip("., ")
            if len(candidate) > 5:
                result["title"] = candidate
                # The author block is everything before that period; keeping
                # the title/venue in authors_raw pollutes author matching.
                authors_only = before_year[: m.start()].strip().rstrip("., ")
                if len(authors_only) > 3:
                    result["authors_raw"] = authors_only
                result["title"], venue_rest = _split_title_venue(candidate)

    # Venue
    result["venue"] = _extract_journal(after_year)
    if not result["venue"] and venue_rest:
        result["venue"] = _extract_venue_after_title(venue_rest)
    if not result["venue"] and result.get("title") and after_year:
        after_title_text = _text_after_title(after_year, result["title"])
        if after_title_text:
            result["venue"] = _extract_venue_after_title(after_title_text)

    # Volume / issue / pages (common formats: 11(22):2614, 10.2, pp. 394-409)
    vp_source = venue_rest or after_year
    vp = re.search(
        r"(?P<vol>\d+)(?!\.\d{4,})(?!\d)\s*[.(](?P<issue>[^).]+)[.)]\s*[:,-]?\s*(?:pp?\.?\s*)?(?P<pages>[\d\u2013\u2014\-–—]+)",
        vp_source,
    )
    if not vp:
        vp = re.search(r"(?P<vol>\d+)(?!\.\d{4,})(?!\d)\s*[:,-]\s*(?P<pages>[\d\u2013\u2014\-–—]+)", vp_source)
    if not vp:
        vp = re.search(r"(?P<vol>\d+)(?!\.\d{4,})(?!\d)\s*[.(](?P<issue>[^).]+)[.)]", vp_source)

    if vp:
        result["volume"] = vp.group("vol")
        try:
            if vp.group("issue"):
                result["issue"] = vp.group("issue")
        except IndexError:
            pass
        try:
            if vp.group("pages") and vp.group("pages") != vp.group("vol"):
                result["pages"] = vp.group("pages")
        except IndexError:
            pass

    # Book publisher
    pub_m = re.search(
        r"((?:[A-Z][A-Za-z .&,-]+(?:Press|Inc\.|Ltd\.|Publishing|Books|Verlag|Edition|Wiley"
        r"|Routledge|Springer|Elsevier|Morgan\s+Kaufmann|Guilford|CRC)))",
        tr,
    )
    if pub_m:
        result["publisher"] = pub_m.group(1).strip()
        if not result.get("ref_type"):
            result["ref_type"] = "book"

    # Thesis detection
    if re.search(r"\b(?:Master'?s thesis|PhD thesis|dissertation)\b", tr, re.IGNORECASE):
        if not result.get("ref_type"):
            result["ref_type"] = "thesis"
        # Extract university/institution
        uni_m = re.search(
            r"(?:Master'?s thesis|PhD thesis|dissertation)[,.]\s*(.+?)(?:[,.]|$)", tr, re.IGNORECASE
        )
        if uni_m:
            result["publisher"] = uni_m.group(1).strip()

    _infer_type_from_markers(tr, result)


def _extract_title(text, markers):
    """Extract title from after-year text by finding where venue starts."""
    best_pos = len(text)
    for marker in markers:
        for m in re.finditer(marker, text):
            # Skip markers near position 0 — the title itself may start with
            # words like "Review", "Proceedings", or "Computational" that also
            # appear in marker lists. Require the marker to be at least 5
            # characters into the text to avoid truncating on first title words.
            if m.start() > 4 and m.start() < best_pos:
                best_pos = m.start()
    candidate = text[:best_pos].strip().rstrip("., ")
    # Filter: must be substantial and not look like an ISBN/DOI/URL leftover.
    # Strip leading quote marks (APA/IEEE hybrid format: "Title". In: ...)
    # so the alnum check passes for titles starting with quotes.
    stripped = candidate.lstrip("\u201c\u201d\u2018\u2019\"'")
    if (len(stripped) > 5
        and not stripped.startswith("10.")
        and not stripped.lower().startswith(("doi:", "http", "isbn", "issn", "url"))
        and stripped[:1].isalnum()):
        return candidate
    return None


def _extract_journal(text):
    """Extract journal/venue name from after-year text."""
    # "In: Venue Name" pattern
    m = re.search(r"\bIn:\s*(.+?)(?:\s*[,.]\s*(?:pp|vol|[\d])|\s*$)", text)
    if m:
        return m.group(1).strip().rstrip("., ")

    # Pattern after "In" without colon (common in APA)
    m = re.search(r"\bIn\s+(.+?)(?:\s*[,.]\s*(?:pp|vol|[\d])|\s*$)", text)
    if m:
        return m.group(1).strip().rstrip("., ")

    return None


def _text_after_title(after_year, title):
    """Return the portion of after_year that follows the extracted title."""
    title_clean = title.rstrip("., ")
    pos = after_year.find(title_clean)
    if pos != -1:
        return after_year[pos + len(title_clean):]
    return after_year


def _split_title_venue(candidate):
    """Split "Title. Venue, vol(issue):pages" at the sentence period that
    separates the title from the venue.

    Used for year-at-end references ("Authors. Title. Venue, 12(3):45-67,
    2024."), where the whole title+venue block sits before the year.
    Conservative: only splits when the remainder starts like a venue line
    (capitalised word, or a well-known preprint server) and carries a
    comma/colon or a number, so titles that merely contain a period are
    left alone.
    """
    for m in re.finditer(r"(?<![A-Z])\.\s+", candidate):
        title = candidate[: m.start()].strip()
        rest = candidate[m.end():].strip()
        if len(title) < 10 or len(rest) < 4:
            continue
        # Never split inside a leading author list ("Yao, S., et al. Title")
        # — the fallback candidate sometimes still carries the authors.
        if (m.start() < 60 and re.search(r"\bet\s+al\b", title)) or \
                re.match(r"^[A-Z][\w'\u2019-]+,\s*(?:[A-Z]\.|et\s+al)", candidate):
            return candidate, ""
        if not re.match(r"(?:[A-Z]|arXiv\b|bioRxiv\b|medRxiv\b|Zenodo\b|figshare\b)",
                        rest):
            continue
        if not (re.search(r"[,:]", rest[:90]) or re.search(r"\d", rest)
                or re.match(r"(?:In|Proceedings|Journal|Transactions|arXiv|Zenodo)\b", rest)):
            continue
        # Don't split on an abbreviation that ends the title's first words.
        if re.search(r"\b(?:e\.g|i\.e|et al|vs|cf|Vol|No|Fig|Eq)\.$", title, re.I):
            continue
        return title, rest
    return candidate, ""


def _extract_venue_after_title(text):
    """Extract venue name from text that follows the title (no In: prefix)."""
    text = text.lstrip(". ")
    # Preferred: the venue ends where a comma/semicolon introduces volume,
    # pages or a DOI ("Remote Sensing of Environment, 107(4):545-558").
    m = re.search(r"[,;]\s*(\d|pp?\.\b|doi\b|https?://)", text)
    if m:
        candidate = text[:m.start()].strip().rstrip(".,; ")
        if len(candidate) > 3:
            return candidate
    # Fallback: up to the first bare number ("Remote Sensing 107(4)").
    m = re.search(r"[,;]?\s*(\d+|pp?\.|doi|https?://)", text)
    if m:
        candidate = text[:m.start()].strip().rstrip(".,; ")
        if len(candidate) > 3:
            return candidate
    # Fallback: up to doi/URL
    m = re.search(r"\b(doi|https?://)", text)
    if m:
        candidate = text[:m.start()].strip().rstrip(".,; ")
        if len(candidate) > 3:
            return candidate
    return None


def _infer_type_from_markers(tr, result):
    t = result.get("ref_type")
    if t:
        return
    low = tr.lower()
    if result.get("url") and not result.get("venue"):
        result["ref_type"] = "webpage"
    elif "conference" in low or "proceedings" in low or "workshop" in low:
        result["ref_type"] = "conference"
    elif any(kw in low for kw in ["journal", "transactions", "letters", "review", "isprs"]):
        result["ref_type"] = "journal"
    elif result.get("publisher"):
        result["ref_type"] = "book"
    elif "thesis" in low or "dissertation" in low:
        result["ref_type"] = "thesis"
    elif "report" in low:
        result["ref_type"] = "report"
    else:
        result["ref_type"] = "other"


def parse_all(text, style=None):
    """Split and parse all references in a text block."""
    if style is None:
        style = detect_style(text)
    refs = split_references(text, style)
    return [parse_reference(r, style) for r in refs]
