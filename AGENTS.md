# AGENTS.md

This file helps AI assistants understand the project structure, conventions, and common tasks.

## Project Structure

```
reference-checking/
├── README.md
├── AGENTS.md
├── LICENSE                   # MIT License
├── .gitignore                # Ignores extracted/, theses/, search_cache/, *config.local.json, *.log
├── config.example.json       # Example config (committed)
├── requirements.txt          # Pinned direct Python dependencies
├── config.local.json         # API keys & model settings (gitignored)
├── omlx.config.local.json    # OMLX-specific config (gitignored)
├── results_summary.csv       # Generated: per-thesis verdict counts (gitignored)
├── theses_index.csv          # Generated: MyCase metadata per finished thesis (gitignored)
├── ongoing_index.csv         # Generated: MyCase metadata per ongoing thesis (gitignored)
├── mycase_session.json       # MyCase OIDC tokens, short-lived (gitignored)
├── mycase_profile/           # Playwright browser profile for MyCase login (gitignored)
├── mycase_probe/             # MyCase API traffic dumps from --probe (gitignored)
├── scripts/
│   ├── __init__.py
│   ├── 0_download_mycase.py       # MyCase: download theses + metadata to theses_index.csv
│   ├── 1_extract_references.py   # PDF → raw text extraction (single + two-column)
│   ├── 2_parse_references.py     # raw text → structured JSON
│   ├── 2b_llm_parse_refine.py    # optional: LLM re-parsing of poorly parsed refs
│   ├── 3_lookup_references.py    # API lookups (CrossRef + Sem. Scholar)
│   ├── 4_assess_references.py    # heuristic verdicts
│   ├── 5_llm_refine.py           # LLM refinement with web search (on by default)
│   ├── batch_llm_refine.py       # parallel LLM refinement across theses (no argparse)
│   ├── evaluate.py               # benchmark builder and pipeline evaluator
│   ├── generate_summary_csv.py   # reusable: generates results_summary.csv
│   ├── generate_per_thesis_reports.py  # reusable: one MD report per thesis
│   ├── export_reports_pdf.py           # MD → PDF batch conversion (pandoc + lualatex, no argparse)
│   ├── emoji_header.tex          # LaTeX emoji mappings for PDF export
│   └── utils/
│       ├── __init__.py
│       ├── config.py             # shared config loader (dotted key access)
│       ├── ref_parser.py         # style detection, splitting, field parsing
│       ├── lookups.py            # CrossRef & Semantic Scholar API clients
│       └── search.py             # DuckDuckGo web search + caching
├── search_cache/                 # web search result cache (gitignored)
├── theses/                       # MSc thesis PDFs from MyCase, "<student number> <name>.pdf" (gitignored)
├── ongoing/                      # theses still in progress, downloaded via --ongoing (gitignored)
├── others/                       # external/other thesis PDFs (gitignored)
├── slides/                       # defence/colloquium slide decks that came from MyCase (gitignored)
├── extracted/                    # output: .txt (gitignored)
├── parsed/                       # output: .json (gitignored)
├── lookups/                      # output: .lookup.json (gitignored)
├── assessments/                  # output: .assessment.json (gitignored)
├── reports/                      # output: per-thesis MD reports + PDFs (gitignored)
└── benchmark/                    # benchmark dataset + results (gitignored)
```

## Key Design Decisions

### 0. MyCase thesis download (step 0)

`scripts/0_download_mycase.py` downloads every finished MSc thesis from
MyCase (mycase.tudelft.nl, TU Delft's Valtimo-based graduation case system)
and builds `theses_index.csv`.

- **Authentication**: SURFconext → TU Delft SSO (NetID + MFA). A Playwright
  browser window opens only for login; a response listener captures the SPA's
  OIDC code exchange (public PKCE client `mycase-console` on
  `auth.tudelft.nl`, realm `mycase`). Access tokens last 5 min, refresh
  tokens 30 min (single-use, rolling) — the script auto-refreshes and saves
  tokens to `mycase_session.json` (0600, gitignored), so back-to-back runs
  skip login entirely.
- **API-first**: after login everything uses plain `requests` with a Bearer
  token — the same endpoints the console uses: `POST /api/v1/case/msc-gra/search`
  (status `["closed"]`), `GET /api/v1/tudelft/document/msc-gra/{uuid}/tab/project`
  (title, grade, presentation date, repository link), and
  `GET /mycase/api/v1/files/?caseid=…&category=…` + `/mycase/api/v1/files/{id}/download/`.
- **File selection**: newest PDF in the `msc-gra-project-finalisation`
  category ("Final Deliverables"); falls back to greenlight → midterm →
  kickoff (proposal) categories only when no final PDF exists. Presentation-
  like filenames are skipped unless nothing else exists. After download, a
  cheap content check (`looks_like_thesis()`) warns when the PDF has no
  references/bibliography section — students sometimes upload their defence
  slides as the newest final deliverable.
- **Outputs**: `theses/{student number} {name}.pdf` and `theses_index.csv`
  (list columns + thesis title, grade, presentation date, repository link,
  final upload time/filename/category, academic year Sep–Aug). Downloads are
  incremental — existing files are skipped.
- **Ongoing theses**: `--ongoing` searches `statusFilter: ["open"]` instead,
  downloads into `ongoing/`, and writes `ongoing_index.csv`. File selection
  switches to newest thesis-like PDF across *all* categories
  (`pick_latest_file()`), since in-progress cases have no final deliverable —
  the most recent draft (midterm/greenlight/proposal) is the one to check.
- Requires the packages in `requirements.txt` (including `playwright` and
  `requests`; run `pip install -r requirements.txt` and
  `playwright install chromium`) and `pdftotext` (poppler) for the content check.

### 1. pdftotext -layout over pdfplumber

The extraction uses `pdftotext -layout` as the primary engine. It preserves indentation: reference start lines begin at column 0, continuation lines are indented. This is critical for the splitting algorithm in `ref_parser.py`.

Fallback to `pdfplumber` if pdftotext is unavailable.

When the standard single-column extraction yields too few lines, a **two-column extraction** fallback (`_extract_two_column_via_split()`) detects column gaps on each page, splits pages into left and right blocks, extracts each independently, and normalizes indentation. This handles theses with two-column reference layouts (~150 lines of code).

The extractor also supports **multiple reference sections** — `find_ref_section()` finds all reference/bibliography headers and concatenates them, supporting theses with per-chapter reference lists.

### 2. Indent-based splitting

`ref_parser._split_author_date()` uses indentation to split references:

- A line at indent 0 that looks like a reference start begins a new reference
- Continuation lines (indent > 0) are appended to the current reference
- A line only starts a new ref if its indent is **strictly less than** the previous line's indent (`<`, not `<=`). This prevents continuation lines that match ref-start patterns (e.g. `"Urban Climate, 58..."`) from being falsely split.

Zero-width format characters (U+200B, U+200C, U+200D, U+200E, U+200F, U+FEFF) that `pdftotext` sometimes inserts are stripped before checking ref-start patterns.

**Bullet lists**: Word/Docs bullet-list reference sections (e.g. `• Smith, J. (2020). ...`) are handled by `_BULLET_RE` in `_split_author_date()`: the glyph (including Symbol-font private-use characters like U+F0B7) is stripped and remembered, and a bulleted line that looks like a ref start always begins a new reference — consecutive bullets sit at the same indent, so only the marker marks the entry boundary. Page-footer lines ("Página 12 de 31", "Page 3 of 7") are filtered by `_HEADER_RE` so all-indented footer paragraphs are not absorbed into the previous reference.

This indent-based approach is more reliable than pattern-matching alone across varied formatting styles.

### 2b. Post-split merge pass

`ref_parser._should_merge_with_next()` runs after the initial indent-based split and re-joins references that were incorrectly split. It handles 5 cases: author-list tails, non-standalone starts, short yearless fragments, short current refs, and yearless continuation fragments. A "completeness" check (ends with period, has a year, has a URL/DOI) prevents over-merging.

A second, **cross-paragraph merge pass** (`_should_merge_across_break()`, applied via `_merge_pass()` in `_split_author_date()`) re-joins references that a PDF's spurious blank lines split into separate paragraphs (wrapped author lists, page ranges, "Retrieved from" + URL, publisher/DOI tails). It is conservative: it merges only when the current fragment obviously cannot end a reference (trailing connective like "and"/"of"/"from", colon/semicolon, unclosed parenthesis, author-list tail where current or next is yearless, or a yearless URL tail after a URL-less current). It never merges across reference-section boundaries (header paragraphs act as barriers) and never absorbs a numbered section heading (`3.3. …`) or an IEEE `[N]`-marked reference. Filtering (`len > 30` + ref-start) is deferred until after this pass so bare continuation paragraphs (pages, URLs) survive to be re-joined.

### 3. Three-way style detection

```python
detect_style(text)  # → 'ieee' | 'apa' | 'apa_initials'
```

Samples the first 40 non-blank lines (excluding lines with ≤10 characters) and counts pattern matches:
- `[N]` → IEEE
- `Last, ` → APA (comma after last name)
- `F. Last` → APA initials first

The winning style must have `>= max(2, len(sample) * 0.15)` matches; otherwise defaults to `apa`.

### 4. Reference start detection

`ref_parser._looks_like_ref_start()` detects the start of a new reference. It recognizes:

| Pattern | Example |
|---------|---------|
| `[N]` | `[1] Author...` |
| `Last, ` | `Smith, J. ...` |
| `F. Last` | `J. Smith ...` |
| `Last M. ` | `Smith JP. (2020)...` |
| Leading digit | `3D geoinformation...` |
| Firstname Lastname | `Nuno Abreu...` |
| Firstname M. Lastname | `John M. Smith...` |
| Org name + year | `European Commission (n.d.)...` |
| Multi-word org + year | `UN-Habitat UNHSP (2024)...` |
| Acronym + year | `FEMA (2017)...` |
| Multi-caps org | `TU Delft...`, `KNMI...` |
| Name with dot | `Bodemdata.nl (n.d.)...` |
| Name with ampersand | `Geonovum & Partners...` |
| Standard numbers | `ISO 19107:2019...`, `ISO 16739-1:2024...` |
| Numbered list | `1. Author...`, `1) Author...` |
| Lowercase surname prefix | `van Capel, A....`, `de Almeida, J.-P....` |
| Several initials | `T. R. H. Holmes, B. Poulter...`, `J. A. Voogt and T. R. Oke.` |
| All-caps org + sentence | `CRAIG. Clermont-cournon...` |
| Acronym with slash | `NASA/JPL ECOSTRESS. ...` |
| Em dash start | `— (2026). Bomen...` |
| Multi-word org w/ particles | `Comité de los Derechos del Niño (2009)...`, `Consejo de Europa (2010)...` |
| Spanish legal instruments | `Ley General de...`, `Código Nacional de...`, `Constitución Política de...` |

The multi-word org pattern (`_ORG_NAME`) is Unicode-aware (org names contain
accented letters like "Niño", "Económico") and allows chains of lowercase
particles (`de`, `del`, `la`, `los`, `y`, `of`, ...) between capitalized words,
so "Consejo Económico y Social de las Naciones Unidas (2005)" matches.

### 5. Title extraction fallback chain

`ref_parser._parse_apa()` extracts the title in two stages:

1. Try extracting from text **after the year** (standard APA format: `Author (year). Title. Venue...`)
2. If that returns nothing useful, try extracting from text **before the year** (handles year-at-end formats: `Author. Title, year`)

The before-year fallback searches for a period not preceded by an uppercase initial — this separates the author list from the title. It handles:
- Titles starting with `A`, `An`, `The`
- Titles starting with a quote (`"Title"`)
- Hyphenated first words (`Spatio-temporal`)
- Digit-prefixed starts (`3D modelling`)

It also trims `authors_raw` to the author block (the title/venue no longer leak
into author matching) and runs `_split_title_venue()` on the candidate.

### 5b. Year-at-end references (biblatex author-year)

Some theses use a biblatex author-year list with full first names and the year
at the **end** of the entry:

```
Nurit Agam, William P. Kustas, … . A vegetation index based technique …
Remote Sensing of Environment, 107(4):545–558, 2007. doi: 10.1016/j.rse.2006.10.006.
```

Nothing useful follows the year, so the standard after-year title extraction
fails and everything before the year is authors + title + venue.
`_split_title_venue()` splits that candidate at the sentence period whose
remainder looks like a venue (capitalised word, or `arXiv`/`bioRxiv`/`Zenodo`/
`figshare`, plus a comma/colon/number or an `In`/`Proceedings` prefix). It never
splits inside a leading author list (`Yao, S., et al. …`). Volume/issue/pages
are then read from the venue tail rather than from the post-year DOI text.

References with no year at all but `n.d.` (`NASA/JPL ECOSTRESS … n.d.`) go
through `_parse_no_year()`, which applies the same author/title/venue split
instead of returning an empty record.

### 6. Year regex with false-positive rejection

`_YEAR_RE = r"\b((?:19|20)\d{2})[a-z]?(?!\.\d{2,})(?!-\d{3,})\b"`

The regex handles suffixed years (`2019b`) and rejects:
- arXiv IDs (`2109.11037` — the `2109` is followed by `.110`)
- ISSN numbers (`2220-9964` — the `2220` is followed by `-996`)

`_YEAR_STRICT_RE` adds `(?<![\d./])`: a year glued to a digit, dot or slash is
inside a DOI or page range (`10.7480/iphs.2016.5.1786`), not the citation.

`_pick_year_match()` chooses which year to use:
1. A **parenthesised** year always wins (`(2019)`, `(2020, October 29)`) — that
   is the citation's own year in author-date styles.
2. Otherwise, if the last year sits after a comma and only DOI/URL/ISSN/
   punctuation follows it (`… 48:109109, 2023. doi: …`), the last year is the
   publication year. This fixes titles/issue numbers that contain a year
   (`… in 2021 for urban microclimate …, 2023.`, `369(1934)`).

### 7. Venue markers as title terminators

`_extract_title()` uses a list of venue/journal name patterns to find where the title ends. These include journal names, publisher names, and bib metadata markers:

```python
venue_markers = [
    r"\bIn\b", r"\b(?:Journal|Proceedings|Transactions|...|ISSN|ISBN|doi\b|https?://)",
]
```

Markers at **position 0** in the text are skipped (the threshold is the first 5 characters) — titles may start with words like "Proceedings" that also appear in the marker list.

For IEEE refs, `_IEEE_VENUE_MARKERS` are used instead — each marker requires a preceding `. ` (sentence boundary) to avoid truncating titles that contain venue-like words (e.g. "Neural" in "NeRF: Representing Scenes as Neural Radiance Fields").

### 8. IEEE unquoted title extraction (year-anchored)

`ref_parser._parse_ieee()` handles IEEE refs without quoted titles in three stages:

1. **Year anchor**: split using `(YYYY)` in parens — everything before is `authors_raw`, everything after is the candidate text
2. **Title via sentence-boundary markers**: `_extract_title()` with `_IEEE_VENUE_MARKERS` finds the first venue/journal marker that has a `. ` before it, treating it as the title-venue boundary
3. **Fallback**: the old `(?<=[a-z])\.\s` split if no year-in-parens is found

This replaces the old approach that split at the first lowercase-letter period, which frequently landed after the title rather than before it, setting the venue/DOI as the "title".

### 9. LLM re-parsing for regex parser failures (step 2b)

`2b_llm_parse_refine.py` uses an LLM (DeepSeek recommended) to re-parse refs
where the regex parser produced poor output. It detects bad parsing via
heuristics (missing/short/long title, venue >100 chars, missing authors/year,
title that looks like a parsing artifact — volume/issue/pages or a URL)
and sends only flagged refs (typically 8-20%) to the API.

The LLM is asked to:
- Reconstruct all fields (`authors_raw`, `year`, `title`, `venue`, `doi`, `raw`)
- Clean venue to just the journal/conference name (stripping vol/issue/pages/DOI)
- Clean title trailing punctuation and soft-hyphen artifacts
- **Detect and split concatenated refs** — when multiple references were merged
  into one "raw" field by the regex splitter, the LLM splits them and inserts
  the new entries into the data with reconstructed `raw` text
- Leave non-academic refs (software, websites) alone — no fabricated venues

When the model answers `[]` it is stating "this is not a reference / nothing
to reconstruct" (typically appendix or body text that leaked past the
extractor). The ref is then marked
`llm_parsing_refinement.verdict = "not_a_reference"` instead of being retried
on every pass; step 3 skips such refs entirely (no API calls) and step 4
assigns them the `not_a_reference` verdict, which flows into reports as its
own category.

Works best with DeepSeek (separate `reasoning_content` / `content` channels).
Qwen models can work but produce verbose chain-of-thought in `content` that
must be extracted from the end of the response. The system prompt uses
`"Output only valid JSON. Never include thinking or reasoning."` to suppress
reasoning output in cooperating models. `max_tokens` is 8000: DeepSeek's
reasoning on hard refs can run 10K+ characters before the JSON answer, and
smaller budgets truncate mid-answer, making the ref fail nondeterministically.
If `content` is empty the JSON is searched in `reasoning_content` as a
fallback.

Processing is one ref per call (no batching) to avoid overwhelming the model.
On DeepSeek v4 Flash: ~3-12s per flagged ref, ~$0.005 per thesis.

### 10. Cascading API lookup strategy with rate limiting

In `lookups.py::lookup_reference()`:
1. DOI available → CrossRef DOI resolution (most reliable)
2. CrossRef title search (regardless of DOI result)
3. Semantic Scholar title search (regardless of previous results, skipped if step 1 or 2 already found a confirmed-quality match)

All methods are tried and the best match (highest confidence, then highest title score) is selected. This avoids getting stuck on a wrong DOI that resolves to an unrelated paper — a title search can still find the correct match.

A shared `_RateLimiter` enforces at most 1 Semantic Scholar request per second globally, even across parallel workers. CrossRef requests are not rate-limited but are indirectly spaced by the batch delay.

All HTTP requests use `_request_with_retry()` which retries up to 3 times on HTTP 429, 5xx, `ConnectionError`, and `Timeout` with exponential backoff.

### 11. Title matching (word bigram Dice)

`lookups._title_similarity()` uses Dice coefficient on word bigrams (not word-set Jaccard):
- Order-aware: `"A B C"` ≠ `"C B A"`
- Threshold for `title_match` boolean: `> 0.7`
- Raw `title_score` propagated to assessment
- Falls back to word-set Jaccard when either title has fewer than 2 words

### 12. Author matching (all authors, not just first)

`lookups._extract_all_author_lastnames()` extracts all last names from `authors_raw`.

- **Scoring** (search ranking): any matching author → +0.2
- **Assessment boolean** (`author_match`): requires BOTH first author matches AND ≥ ceil(half) of all authors match
- Raw `author_score` (proportion matched) propagated to assessment but **not** used for verdict

Limitation: `author_match` only compares last names. A hallucinated reference with real authors' last names but fabricated first names/initials will pass the heuristic check. This is left to the LLM refinement (step 5), which receives the full API author names alongside the reference's initials for comparison.

`_extract_single_lastname()` handles three name formats:
- `Last, F.` (APA comma format) — extracts the word before the comma
- `F. Last` / `J. A. Voogt` (initials first, one or more initials) — extracts the word after the initials
- `Last F.` (IEEE format) — if the last word is all-caps initials (e.g. "JP"), extracts the first word as the last name

`_extract_first_author_lastname()` uses the same initials-prefix pattern, so
"T. R. H. Holmes" → `holmes` rather than an empty string.

### 13. Three-verdict heuristic + LLM refinement

Verdicts are produced in two stages. The heuristic assessment (step 4) distinguishes **confirmed** from **suspicious** from **unverifiable** — it cannot tell whether a suspicious reference is hallucinated or just poorly indexed. The LLM refinement (step 5) makes that distinction, producing the final **HALLUCINATED** or **CONFIRMED** or **SUSPICIOUS** verdict.

The `unverifiable` verdict is assigned to refs not found by any API but that contain a URL (e.g., websites, software docs, Wikipedia, datasets). These are legitimate non-academic sources that academic APIs cannot verify, so they are separated from the `suspicious` count rather than inflating it.

#### Stage 1: Heuristic (`4_assess_references.py::assess_reference()`)

Uses raw similarity scores, boolean flags, and URL detection:
- `title_score < 0.7` → mismatch
- `author_match` is False (first author or majority of authors not found) → mismatch
- `year_diff > 1` → mismatch
- `_has_url(raw)` — detects spaced URLs (`https : / /`) in raw text

Key rules (in priority order):
- Placeholder author ("Anonymous", "Authors of that article") → **suspicious**
- Not found in any API, has a URL → **unverifiable** (web/software ref)
- Not found in any API, no URL → **suspicious** (may still be real but unindexed)
- Found with high confidence, all raw scores pass → **confirmed**
- Found with high confidence, any raw score fails → **suspicious**
- Found with medium confidence, 2+ mismatches → **suspicious**
- Found with low confidence → **suspicious**
- Future year (> current year + 1) → **suspicious**
- Very short title (< 10 chars) → **suspicious**

Possible verdicts: `confirmed` | `suspicious` | `unverifiable` | `not_checked` (when no API lookups were performed)

#### Stage 2: LLM refinement (`5_llm_refine.py`)

The LLM receives the raw reference text, parsed fields, API match scores, and optionally web search results. It can upgrade **confirmed** / downgrade **suspicious** references and assign the **HALLUCINATED** verdict. The LLM's verdict overrides the heuristic assessment in the final output.

The LLM prompt includes a note that `author_score` only checks last names, and encourages the model to compare the reference's first-name initials against the API's full first names. This is the primary defence against fabricated references that reuse real authors' last names with incorrect initials.

Re-runs are idempotent: `refine_assessment()` skips refs that already carry an
`llm_refinement` block, so a second pass only retries refs whose LLM call
previously failed (e.g. unparseable JSON) and keeps earlier refinements.

### 14. Web search fallback (step 5, on by default)

`scripts/utils/search.py::search_web()` uses DuckDuckGo (free, no API key) for refs not found by APIs or where the API match has low confidence/mismatches. Results are cached with 7-day TTL.

Web search is **enabled by default** since the `--no-search` CLI change. It triggers for any ref where the API result has mismatches or low confidence, not just missing refs.

Search queries are built from the reference title (quoted if 3–10 words, unquoted if longer), year (when available), the word "publication", and first author last name. DOIs are used as fallback when no title or author is available.

The LLM receives search results (title, URL, snippet) in its prompt and determines whether the reference is real or fabricated based on the combined evidence.

### 15. URL cleaning (shared between parser and LLM prompt)

The `_clean_urls()` function is defined in both `scripts/utils/ref_parser.py` (used during step 2 parsing) and `scripts/5_llm_refine.py` (used for LLM prompt construction). It removes PDF extraction artifacts from URLs:
- `https : / / www . example . com` → `https://www.example.com`
- Known limitation: `ht tps://` (space between "ht" and "tps") is not handled.

A third copy existed in `scripts/generate_per_thesis_reports.py`; it now imports
the shared function from `scripts/utils/ref_parser.py` (its own loop merged the
words after a URL, e.g. `…/s2-processing. Accessed 16 November 2026` →
`…/s2-processing.Accessed16November2026`).

At PDF-export time, `export_reports_pdf.py` additionally converts bare URLs
inside `code spans` into markdown autolinks before handing the file to pandoc:
a long URL in a `\texttt` code span is unbreakable in LaTeX and overflows the
page margin, while an autolink renders as `\nolinkurl`, which the `url`
package can break at `/ . - _` etc. Code spans without URLs are untouched.

### 16. LLM prompt construction

`5_llm_refine.py` builds prompts with the following features:
- **URL cleaning**: URLs are cleaned before being shown to the LLM
- **Raw scores displayed**: the prompt shows `Title score: 0.8 ✓` and `Author score: 0.0 ✗ (API authors: ...)` instead of bare booleans — makes mismatches harder for the LLM to ignore
- **Search triggered broadly**: web search runs for any ref where `lookup_found` is false, confidence is low/medium, or any raw score indicates a mismatch
- **Evidence-citing instruction**: the system prompt requires the LLM to reason step by step and cite specific scores and discrepancies in its reasoning, rather than producing vague justifications

### 17. LLM JSON parsing

`5_llm_refine.py::call_llm()` handles DeepSeek's response format where chain-of-thought is in `reasoning_content` and the final answer is in `content`. Three parsing attempts are tried, **all on `content` only** (not `reasoning_content`, which may contain braces and JSON fragments):

1. Direct `json.loads()` of `content`
2. Extract JSON from markdown code block ` ```json {...} ``` `
3. Find first `{` and last `}` in `content`

`max_tokens` is set to 6000 to give room for DeepSeek's reasoning content alongside the JSON response.

### 18. Shared config loader

`scripts/utils/config.py` provides a `get(key, default)` function with dotted key access (e.g. `get("llm.api_key")`). Lookup order: `config.local.json` → env var (e.g. `LLM_API_KEY`, or `OPENAI_API_KEY` as a fallback for `llm.api_key`) → default value. Used by all scripts that need API keys or model settings.

## Convention: Entry Points

Most scripts in `scripts/` use `argparse` for CLI args and can be run as:
```bash
PYTHONPATH="." python scripts/<script_name>.py <args>
```

Exceptions: `batch_llm_refine.py` and `export_reports_pdf.py` use raw `sys.argv` or no CLI args at all (settings come from config or are hardcoded).

Scripts operate on files in `extracted/` by convention but accept any path.

## Convention: Configuration File

Sensitive or environment-specific settings are stored in `config.local.json`
at the project root (gitignored). Fallback order: `config.local.json` → env
var → hardcoded default.

An example config (`config.example.json`) is committed to the repo for reference.

Supported keys:
```json
{
    "llm": {
        "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-..."
    },
    "semantic_scholar": {
        "api_key": "..."
    }
}
```

Corresponding env vars: `LLM_MODEL`, `LLM_BASE_URL`, `LLM_API_KEY` (or
`OPENAI_API_KEY` as a fallback), `SEMANTIC_SCHOLAR_API_KEY`.

## Common Tasks

### Download theses from MyCase

```bash
# Everything: metadata for all finished cases + incremental PDF downloads
PYTHONPATH="." python scripts/0_download_mycase.py

# Variants
PYTHONPATH="." python scripts/0_download_mycase.py --limit 2      # test run
PYTHONPATH="." python scripts/0_download_mycase.py --no-download  # refresh theses_index.csv only
PYTHONPATH="." python scripts/0_download_mycase.py --probe        # dump API traffic to mycase_probe/
PYTHONPATH="." python scripts/0_download_mycase.py --rename-existing  # rename old-style files
PYTHONPATH="." python scripts/0_download_mycase.py --ongoing      # in-progress cases -> ongoing/
```

A browser window opens for NetID + MFA login when the saved session
(~30 min) has expired. Old manually-downloaded files (`firstname lastname.pdf`)
can be migrated to the new `<student number> <name>.pdf` names with
`--rename-existing` after the index has been written once.

### Add a new reference style to the parser

1. Add detection pattern in `ref_parser.detect_style()`
2. Add split logic in `ref_parser._split_author_date()` or `_split_ieee()`
3. Add parse function `ref_parser._parse_newstyle()`
4. Wire it up in `ref_parser.parse_reference()`

### Improve section-end detection in extraction

`1_extract_references.py::_NEXT_SECTION` regex controls what signals the end of the reference section. Add patterns for new appendix/section header formats there.

The reference-section *start* is detected by `_REF_HEADERS`, which covers
English/Dutch headers plus Spanish ones ("Referencias", "Bibliografía",
"Bibliografía inicial", optionally prefixed by a lettered list marker like
"j) "). Long but unmistakable headings beyond the 60-char end-of-section
length gate are matched by `_HARD_SECTION_BREAK` (up to 100 chars,
case-sensitive so mid-sentence wrapped lines never trigger a break) —
currently Spanish "Sección <roman numeral>" headings, used by
proposal/letter-style documents.

Recognised end-of-section shapes include: appendix subsection headers
(`A.1. <title>`), lone letter divider lines (`A` on its own line), figure or
table caption starts (`Figure A.1:`), numbered sections (`4.1.`, `4.`),
including two-column merged header pairs (`4. Closing discussion   5.
Reproducibility` — matched via whitespace-collapsed comparison), and running
headers with a page number (`62   Chapter 4`). Page headers that name the
references chapter itself (`Chapter REFERENCES`, with or without page number)
must NOT end the section — they are excluded with a negative lookahead so
multi-page reference chapters are kept intact. The FIG conference-paper
template's trailing sections (`CONTACTS`, `BIOGRAPHY`, `BIOGRAPHICAL NOTES`,
all-caps only) also end the reference section — added for FIG proceedings
papers, which place author contact blocks and biographies right after the
reference list.

### Update API endpoints

API URLs are defined at the top of `lookups.py`. Rate limits, headers, and timeouts are configurable.

### Add a new lookup source

1. Implement a `lookup_xxx()` function in `lookups.py` following the `_make_result()` pattern
2. Add it to the cascade in `lookup_reference()`
3. Add scoring in `lookups.lookup_batch()`

### Swap the web search provider

1. Edit `scripts/utils/search.py::search_web()` to use a different API (Google Custom Search, SerpAPI, Bing)
2. Update the return format to match `[{title, url, snippet}]`
3. Add any API key handling via environment variables

### Tune the LLM prompt

Prompt construction logic is in `5_llm_refine.py::build_prompt()`. Key levers:
- Which API match fields are shown (raw scores, matched author list, etc.)
- Whether and when web search results are included
- System prompt tone and constraints

Edit the prompt to change how the LLM weighs different evidence types.

### Add a new heuristic verdict condition

Verdict logic is in `4_assess_references.py::assess_reference()`. Add new rules
in the appropriate branch (found vs. not found, confidence level, etc.).
The `_has_url()` helper detects spaced URLs. The `_check_implausible()` function
flags refs that lack year, contain placeholder text, or have no venue/DOI/URL.

### Run the benchmark evaluation

```bash
# Build the dataset (no API calls, quick):
python scripts/evaluate.py --parsed-dir parsed/ --build-only --benchmark benchmark/dataset.json

# Full evaluation with API lookups (slow):
python scripts/evaluate.py --parsed-dir parsed/ --num-real 200 --num-mutated 100 --output benchmark/results.json

# Re-evaluate from cached dataset with LLM refinement:
python scripts/evaluate.py --benchmark benchmark/dataset.json --llm-refine
```

### Run LLM parsing refinement (optional, after step 2)

Fixes regex parser failures including concatenated refs (splitting errors):

```bash
# All theses
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/*.json

# Single thesis
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/thesis_refs.json
```

Uses the same LLM config as step 5. Designed for DeepSeek (separate
reasoning_content avoids chain-of-thought contamination). Only flagged refs
(8-20% of total) are sent to the API; well-parsed refs are skipped.

### Ad-hoc testing

To test the pipeline end-to-end on a single thesis:
```bash
name="thesis_name.pdf"
PYTHONPATH="." python scripts/1_extract_references.py "theses/$name" -d extracted/ -f
PYTHONPATH="." python scripts/2_parse_references.py "extracted/${name%.pdf}_refs.txt" -d parsed/ -f
PYTHONPATH="." python scripts/2b_llm_parse_refine.py "parsed/${name%.pdf}_refs.json"      # optional
PYTHONPATH="." python scripts/3_lookup_references.py "parsed/${name%.pdf}_refs.json" -d lookups/ --delay 1.0 -f
PYTHONPATH="." python scripts/4_assess_references.py "lookups/${name%.pdf}_refs.lookup.json" -d assessments/ -f
PYTHONPATH="." python scripts/5_llm_refine.py "assessments/${name%.pdf}_refs.lookup.assessment.json"
```

### Run parallel LLM refinement across all theses

```bash
PYTHONPATH="." python scripts/batch_llm_refine.py
```

### Generate the summary CSV table

```bash
PYTHONPATH="." python scripts/generate_summary_csv.py
```

### Generate per-thesis Markdown reports

```bash
PYTHONPATH="." python scripts/generate_per_thesis_reports.py
# Or for specific theses:
PYTHONPATH="." python scripts/generate_per_thesis_reports.py --thesis example_thesis
```

### Generate per-thesis PDF reports

```bash
# All reports in the reports/ directory
PYTHONPATH="." python scripts/export_reports_pdf.py

# A single report
PYTHONPATH="." python scripts/export_reports_pdf.py reports/example_thesis.md

# All reports in a given directory
PYTHONPATH="." python scripts/export_reports_pdf.py reports/
```

Requires `pandoc` with a LuaLaTeX engine (TeX Live).

### Run the full pipeline on all theses

```bash
rm -rf extracted/ parsed/ lookups/ assessments/
mkdir -p extracted parsed lookups assessments
PYTHONPATH="." python scripts/1_extract_references.py theses/*.pdf -d extracted/ -f
PYTHONPATH="." python scripts/2_parse_references.py extracted/*.txt -d parsed/ -f
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/*.json                          # optional
PYTHONPATH="." python scripts/3_lookup_references.py parsed/*.json -d lookups/ --delay 1.0 --workers 4 -f
PYTHONPATH="." python scripts/4_assess_references.py lookups/*.lookup.json -d assessments/ -f
PYTHONPATH="." python scripts/batch_llm_refine.py
PYTHONPATH="." python scripts/generate_summary_csv.py
PYTHONPATH="." python scripts/generate_per_thesis_reports.py
```

## Known Limitations

- **MyCase sessions are short** — access tokens 5 min, refresh tokens 30 min; runs more than ~30 min apart require a fresh NetID + MFA login in the opened browser window
- **MyCase API is undocumented** — endpoints were reverse-engineered from the console's own traffic; if TU Delft updates MyCase, re-run with `--probe` to inspect the new call shapes
- **Final-file heuristic** — the newest PDF in the finalisation category is assumed to be the thesis; a student uploading e.g. an appendix PDF after the thesis would be mispicked (inspect `final_upload_filename` in the CSV). Observed for four 2026 cases: the newest "final" upload was the defence slide deck ("ThesisA4_...", "A4 ...", "Thesis Final ..."), so the downloaded file had no references section. The post-download `looks_like_thesis()` check now warns about this; the real thesis was then picked manually from the other finalisation uploads and the slides moved to `slides/`
- **`--rename-existing` can lock in the wrong file** — old manually-downloaded files (e.g. colloquium slides named after the student) get renamed to the canonical `<student number> <name>.pdf`, and the incremental download then skips the real final thesis because the target exists. If a thesis PDF has no references section, delete the local file and re-run the downloader
- **Student name display quirk** — MyCase sometimes repeats the name (`Firstname Middlename Firstname Middlename Lastname`); `normalise_name()` collapses the doubling

- **Title extraction** for APA-style refs can be imprecise — the parser uses venue-marker heuristics that miss some journal names; the before_year fallback may fail on org-name refs where the author-title period is preceded by uppercase (e.g., `AHN. Kwaliteitsbeschrijving...`)
- **Appendix boundary detection** sometimes misses letter-only appendix headers (e.g. "E   Mosaic...")
- **Low find rates for non-academic refs** — webpages, reports, and non-English sources are poorly indexed by CrossRef
- **Rate limiting** from Semantic Scholar may cause high error counts during batch lookups; the shared `_RateLimiter` enforces 1 request/sec globally
- **DuckDuckGo reliability** — the free search backend sometimes returns no or irrelevant results; rate limits vary and may cause `ConnectError` for some queries
- **PDF extraction artifacts** — URLs with spaces between characters (e.g. `https : / / www . example . com`) are partially cleaned but some may still reach the LLM prompt
- **`ht tps://` spacing not handled** — the URL cleaner handles `https : / /` but not `ht tps://` (space between "ht" and "tps")
- **IEEE unquoted-title fallback** — an IEEE ref with no quoted title AND no `(YYYY)` in parens falls back to the old period-split heuristic, which may still fail
- **Year extraction picks the first valid 4-digit number** — arXiv IDs, regulation numbers (e.g. `2024/1275`), and DOI years may be picked before the actual publication year; arXiv and ISSN false positives are rejected, but regulation numbers are not
- **LLM over-flags institutional webpages as hallucinated** — refs with organizational authors and URLs (TU Delft labs, research groups, datasets) are often flagged hallucinated when web search comes up empty; the LLM does not always respect the `unverifiable` heuristic verdict, though enabling `--search` (now default) mitigates this
- **LLM JSON parsing** — if both `content` and `reasoning_content` are searched, braces in reasoning can confuse extraction; the fix is to search `content` only, but some models may put JSON in `reasoning_content`
- **Reference count varies by parser version** — improvements to splitting (U+200C handling, indent logic, ref-start patterns) change the number of refs produced; counts are not stable across parser versions
- **Step 2b split refs have reconstructed `raw` fields** — the LLM rebuilds the citation text from extracted fields, which may differ slightly from the original PDF text. Downstream steps (lookup, assessment) use the reconstructed text, which preserves the citation content even if formatting varies
- **Author last name extraction** — `_extract_single_lastname()` handles "Last, F.", "F. Last", and "Last F." (IEEE) but may misidentify compound last names when the final word is initials
- **`evaluate.py` duplicates assessment logic** — lines 192-313 contain an inlined copy of `4_assess_references.py` verdict logic; the two implementations risk diverging over time
