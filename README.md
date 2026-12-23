# Reference Checking

A research pipeline for screening reference lists in MSc thesis PDFs for
suspicious or fabricated citations. It combines PDF text extraction, structured
reference parsing, CrossRef and Semantic Scholar lookups, heuristic assessment,
and optional LLM refinement with web search.

Theses can be downloaded from TU Delft's MyCase system (optional step 0).
Verdicts are screening hints for human review, not proof that a reference is
fabricated.

## Workflow

```
MyCase (optional)
  └─ 0_download_mycase.py → theses/*.pdf + theses_index.csv
        └─ 1_extract_references.py → extracted/*.txt
              └─ 2_parse_references.py → parsed/*.json
                    ├─ 2b_llm_parse_refine.py (optional, updates in place)
                    └─ 3_lookup_references.py → lookups/*.lookup.json
                          └─ 4_assess_references.py → assessments/*.assessment.json
                                └─ 5_llm_refine.py (updates in place)
                                      ├─ generate_summary_csv.py → results_summary.csv
                                      ├─ generate_per_thesis_reports.py → reports/*.md
                                      └─ export_reports_pdf.py → reports/*.pdf
```

| Step | Script | What it does |
|------|--------|--------------|
| 0 | `0_download_mycase.py` | Downloads finished MSc theses and metadata from MyCase (mycase.tudelft.nl). Opens a browser for NetID + MFA login only when the saved session has expired; downloads are incremental. |
| 1 | `1_extract_references.py` | Extracts the reference/bibliography section from a PDF using `pdftotext -layout`, with `pdfplumber` and two-column fallbacks. |
| 2 | `2_parse_references.py` | Splits references, detects style (IEEE / APA / APA initials), and extracts fields (title, authors, year, DOI, venue, URL). |
| 2b | `2b_llm_parse_refine.py` | **Optional.** Re-parses poorly parsed refs with an LLM: cleans titles/venues, splits concatenated refs, and marks leaked non-reference text. |
| 3 | `3_lookup_references.py` | Looks up each reference via CrossRef and Semantic Scholar with retry/backoff and selects the best match. |
| 4 | `4_assess_references.py` | Assigns heuristic verdicts (`confirmed`, `suspicious`, `unverifiable`, `not_checked`, or `not_a_reference`). |
| 5 | `5_llm_refine.py` | Refines `suspicious` refs using an LLM and optional web search, producing final `CONFIRMED`, `SUSPICIOUS`, or `HALLUCINATED` refinements. **Web search is on by default.** |
| — | `generate_summary_csv.py` | Builds `results_summary.csv` from assessment JSONs. |
| — | `generate_per_thesis_reports.py` | Builds one Markdown report per assessed thesis. |
| — | `export_reports_pdf.py` | Converts a Markdown report (or a directory of reports) to PDF with Pandoc + LuaLaTeX. |
| — | `evaluate.py` | Builds a benchmark from parsed references and evaluates the pipeline. |
| — | `batch_llm_refine.py` | Runs step 5 across `assessments/*.assessment.json` in parallel. No CLI options. |

## Requirements

- **Python 3.10+**
- `pdftotext` from [poppler](https://poppler.freedesktop.org/) — recommended
  primary extractor. On macOS: `brew install poppler`
- Python packages: `requests`, `pdfplumber`, `playwright` (step 0), and `ddgs`
  (web search in step 5). The legacy `duckduckgo-search` import is also
  accepted as a fallback.
- For PDF export: `pandoc` and a LuaLaTeX engine (TeX Live), including the
  `emoji` LaTeX package. `scripts/emoji_header.tex` currently selects the
  `Apple Color Emoji` font, so PDF export assumes that macOS font is
  installed.

```bash
python -m pip install requests pdfplumber playwright ddgs
playwright install chromium
```

Run commands from the repository root with `PYTHONPATH="."` so the shared
`scripts.utils` imports resolve.

## Configuration

Copy the committed example and fill in your keys:

```bash
cp config.example.json config.local.json
```

```json
{
    "llm": {
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-your-key-here"
    },
    "semantic_scholar": {
        "api_key": "your-ss-api-key-here"
    }
}
```

The LLM settings can point at any OpenAI-compatible chat-completions endpoint
(the project has also been run against DeepSeek models; adjust `model` and
`base_url`). `semantic_scholar.api_key` is optional.

Lookup order: `config.local.json` → environment variable → hardcoded default.
Supported environment variables are `LLM_MODEL`, `LLM_BASE_URL`, `LLM_API_KEY`,
and `SEMANTIC_SCHOLAR_API_KEY`. The loader maps config key `llm.api_key` to
`LLM_API_KEY`; it does not read `OPENAI_API_KEY`, despite that name appearing
in a few CLI error messages.

## Usage

In the output paths below, `{stem}` is the input PDF filename without `.pdf`.

### Step 0: Download theses from MyCase (optional)

Downloads every **finished** MSc Graduation Project case visible to your
MyCase account (an MSc Coordinator / Graduation Viewer role is required):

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

A Chromium window opens for login (SURFconext → NetID + MFA) when the saved
session has expired. TU Delft tokens are short-lived (5 min access, 30 min
rolling refresh), so back-to-back runs reuse `mycase_session.json`
automatically; a fresh login is needed after the refresh window expires.

Outputs:

- `theses/{student number} {name}.pdf` — newest *thesis* PDF from each case's
  "Final Deliverables" section (proposals and plans are skipped where
  possible; already-downloaded files are skipped). A content check warns when
  the chosen PDF has no references section (for example, defence slides
  uploaded as the newest final file).
- `theses_index.csv` — per-case metadata: student name/number, faculty,
  programme, supervisor, created/modified dates, thesis title, grade,
  presentation date, repository link, final upload time and filename, and
  academic year (Sep–Aug).
- With `--ongoing`: `ongoing/{student number} {name}.pdf` and
  `ongoing_index.csv` for cases still in progress (status `open`), choosing
  the newest thesis-like draft across upload categories.

These outputs contain personal and academic data. They are gitignored and
must not be committed.

### Step 1: Extract reference text

```bash
PYTHONPATH="." python scripts/1_extract_references.py theses/*.pdf --output-dir extracted/
```

Add `--force` / `-f` to overwrite existing outputs. Output:
`extracted/{stem}_refs.txt`.

### Step 2: Parse references

```bash
PYTHONPATH="." python scripts/2_parse_references.py extracted/*.txt --output-dir parsed/
```

Add `--force` / `-f` to overwrite existing outputs. Output:
`parsed/{stem}_refs.json`. For one file, `--show` / `-s` prints the parsed
JSON when `--output` is also supplied.

### Step 2b: LLM parsing refinement (optional)

Post-processes parsed refs to fix regex parser failures:

- **Venue cleaning**: strips volume/issue/pages/DOI from venue fields
- **Title cleaning**: removes trailing punctuation and soft-hyphen artifacts
- **Concatenated reference splitting**: splits refs merged by the regex
  splitter into individual entries with reconstructed `raw` fields
- **Non-reference detection**: marks body/appendix text that leaked into the
  reference section as `not_a_reference`

It uses the same `llm` configuration as step 5 and an OpenAI-compatible
chat-completions API. DeepSeek is recommended for its separate reasoning
channel, but other compatible models can work.

```bash
# All parsed files
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/*.json

# Dry-run to see which refs would be re-parsed without calling the API
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/*.json --dry-run
```

- `--skip-existing` is the default; use `--no-skip-existing` to re-process
  already refined refs.
- `--dry-run` prints prompts without calling the API.

Output: parsed JSON updated in-place with `llm_parsing_refinement` metadata.
Splitting concatenated refs can increase the reference count.

### Step 3: API lookups

```bash
PYTHONPATH="." python scripts/3_lookup_references.py parsed/*.json \
  --output-dir lookups/ --delay 1.0 --workers 4
```

- `--output-dir` / `-d`: output directory; without it, lookup files are
  written next to the parsed input files.
- `--delay`: seconds between lookups (default: 1.0)
- `--workers N`: process N thesis files in parallel (default: 1)
- `--limit N`: only look up the first N references per thesis
- `--force` / `-f`: overwrite existing lookup outputs

Output: `lookups/{stem}_refs.lookup.json` when `--output-dir lookups/` is used.

### Step 4: Heuristic assessment

```bash
PYTHONPATH="." python scripts/4_assess_references.py lookups/*.lookup.json --output-dir assessments/
```

Add `--force` / `-f` to overwrite existing outputs. Output:
`assessments/{stem}_refs.lookup.assessment.json`.

### Step 5: LLM refinement

Re-evaluates problematic refs (`suspicious` or `hallucinated`) using an LLM,
with web search available for API-missed and low-confidence refs. Web search
is enabled by default; use `--no-search` to disable it. Refs that already have
an `llm_refinement` are skipped, so re-runs only retry unfinished/problematic
ones.

```bash
# All assessments sequentially
PYTHONPATH="." python scripts/5_llm_refine.py assessments/*.assessment.json

# All assessments in parallel (recommended; reads assessments/ and uses 3 workers)
PYTHONPATH="." python scripts/batch_llm_refine.py

# Dry-run to see prompts only (no API calls)
PYTHONPATH="." python scripts/5_llm_refine.py assessments/*.assessment.json --dry-run

# Debug mode (show raw LLM responses)
PYTHONPATH="." python scripts/5_llm_refine.py assessments/*.assessment.json --debug
```

- `--delay`: seconds between LLM calls (default: 0.5)
- `--search-delay`: seconds between web searches (default: 1.0)
- `--no-search`: disable web search
- `--dry-run`: print prompts without calling any API
- `--debug`: print raw LLM responses

Output: assessment JSON files updated in-place with `llm_refinement` added per
reference and an `llm_refinement_summary` at the top level.

### Generate reports

```bash
# CSV summary
PYTHONPATH="." python scripts/generate_summary_csv.py

# Per-thesis Markdown reports
PYTHONPATH="." python scripts/generate_per_thesis_reports.py

# Reports for one thesis (case-insensitive filename-prefix filter)
PYTHONPATH="." python scripts/generate_per_thesis_reports.py --thesis example_thesis

# Convert all Markdown reports in a directory to PDF
PYTHONPATH="." python scripts/export_reports_pdf.py reports/

# Or convert one Markdown report
PYTHONPATH="." python scripts/export_reports_pdf.py reports/example_thesis.md
```

`export_reports_pdf.py` accepts exactly one argument: either a single `.md`
file or a directory (all `*.md` files directly inside it). Passing several
files is not supported. Outputs are `results_summary.csv`, `reports/{stem}.md`,
and matching `.pdf` files beside each Markdown report.

Note: `generate_summary_csv.py` currently does not include a
`not_a_reference` column in its CSV totals; `generate_per_thesis_reports.py`
does show that category.

### Full pipeline

```bash
# Optional: fetch/download theses first
PYTHONPATH="." python scripts/0_download_mycase.py

# WARNING: the next line deletes existing derived outputs
rm -rf extracted/ parsed/ lookups/ assessments/
mkdir -p extracted parsed lookups assessments

PYTHONPATH="." python scripts/1_extract_references.py theses/*.pdf -d extracted/ -f
PYTHONPATH="." python scripts/2_parse_references.py extracted/*.txt -d parsed/ -f
PYTHONPATH="." python scripts/2b_llm_parse_refine.py parsed/*.json           # optional
PYTHONPATH="." python scripts/3_lookup_references.py parsed/*.json -d lookups/ --delay 1.0 --workers 4 -f
PYTHONPATH="." python scripts/4_assess_references.py lookups/*.lookup.json -d assessments/ -f
PYTHONPATH="." python scripts/batch_llm_refine.py
PYTHONPATH="." python scripts/generate_summary_csv.py
PYTHONPATH="." python scripts/generate_per_thesis_reports.py
PYTHONPATH="." python scripts/export_reports_pdf.py
```

### Benchmark evaluation

```bash
# Build the dataset without API calls
PYTHONPATH="." python scripts/evaluate.py --parsed-dir parsed/ --build-only --benchmark benchmark/dataset.json

# Run a full evaluation (API calls; slow)
PYTHONPATH="." python scripts/evaluate.py --parsed-dir parsed/ --num-real 200 --num-mutated 100 --output benchmark/results.json

# Re-evaluate a cached dataset with LLM refinement
PYTHONPATH="." python scripts/evaluate.py --benchmark benchmark/dataset.json --llm-refine
```

`benchmark/` is gitignored. The benchmark dataset and results are generated
artifacts, not committed data.

## Output Format

Each assessment file is a top-level object containing both the lookup-enriched
references and parallel per-reference assessments. Abridged example:

```json
{
  "thesis": "example_thesis",
  "generated": "2026-01-01T12:00:00",
  "total_refs": 1,
  "lookup_summary": {"total": 1, "found": 1, "pct_found": 100.0},
  "verdict_counts": {"confirmed": 1},
  "suspicious_refs": 0,
  "references": [
    {
      "raw": "Full reference text from the PDF",
      "title": "Parsed title",
      "authors_raw": "Parsed author string",
      "year": 2023,
      "venue": "Journal or conference",
      "doi": "10.xxxx/...",
      "url": null,
      "lookup": {
        "overall_found": true,
        "overall_confidence": "high",
        "best_match": {"title_score": 1.0, "author_score": 1.0, "year_diff": 0}
      }
    }
  ],
  "assessments": [
    {
      "index": 0,
      "raw": "Full reference text from the PDF",
      "verdict": "confirmed",
      "reason": "Found with high confidence",
      "title": "Parsed title",
      "year": 2023,
      "authors_raw": "Parsed author string",
      "doi": "10.xxxx/...",
      "lookup_found": true,
      "lookup_confidence": "high",
      "matched_title": "Matched paper title",
      "title_score": 1.0,
      "title_similar": true,
      "author_score": 1.0,
      "author_match": true,
      "year_diff": 0,
      "year_match": true
    }
  ],
  "suspicious_list": [],
  "red_flags": []
}
```

The JSON above is abridged: individual API lookup records (`lookup.lookups`)
are omitted, and entries can additionally carry `llm_parsing_refinement`
(step 2b) or `llm_refinement` (step 5).

Verdicts:

| Verdict | Meaning |
|---------|---------|
| **confirmed** | API lookup passed the heuristic checks |
| **suspicious** | Not found, or found with mismatches; warrants human review |
| **hallucinated** | Flagged as fabricated by the LLM refinement (the heuristic never assigns this) |
| **unverifiable** | Not found in academic APIs but has a URL and no implausibility flags; likely a web/software/data source |
| **not_checked** | No API lookups were performed for this reference |
| **not_a_reference** | Step 2b judged this text not to be a citation (leaked body/appendix text) |

## Reference Style Detection

| Style | Pattern | Example |
|-------|---------|---------|
| IEEE | `[N]` numbered | `[1] A. Author. "Title". In: Journal...` |
| APA | `Last, F. (Year)` | `Smith, J. (2020). Title. Journal...` |
| APA initials | `F. Last (Year)` | `J. Smith (2020). Title. Journal...` |

## Data handling and privacy

- Local-only data and generated artifacts are excluded via `.gitignore`:
  `theses/`, `ongoing/`, `others/`, `slides/`, `extracted/`, `parsed/`,
  `lookups/`, `assessments/`, `benchmark/`, `reports/`, `search_cache/`,
  `results_summary.csv`, `theses_index.csv`, `ongoing_index.csv`,
  `*config.local.json`, `mycase_session.json`, `mycase_profile/`,
  `mycase_probe/`, and Python cache files.
- Generated outputs and MyCase metadata include student names, student
  numbers, grades, and thesis text. Keep them local and never force-add them.
- `mycase_session.json` holds short-lived OIDC tokens and `mycase_profile/`
  holds a browser profile; treat both as credentials. `--probe` writes MyCase
  API request/response bodies to `mycase_probe/`, which can also contain
  personal data.
- Steps 2b and 5 send reference text/metadata to an external LLM API; step 5
  can also send search queries to DuckDuckGo. Check permissions before
  processing confidential or unpublished material.
- `config.local.json` contains API keys; do not commit or share it.

## Notes and known limitations

- **pdftotext** is strongly recommended over pdfplumber.
- API lookups are rate-limited; `--delay` controls spacing. Semantic Scholar
  requests use a shared global rate limiter.
- Web search results are cached in `search_cache/` with a 7-day TTL.
- Web search is **on by default** in step 5 (`--no-search` to disable).
- The MyCase API is undocumented (reverse-engineered from the console's own
  traffic); if downloads break, re-run step 0 with `--probe` to inspect current
  API shapes.

## License

MIT License. See [LICENSE](LICENSE).
