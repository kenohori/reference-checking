#!/usr/bin/env python3
"""Download finished MSc theses and metadata from MyCase (mycase.tudelft.nl).

MyCase is TU Delft's Valtimo-based graduation case system. Login goes through
SURFconext -> TU Delft SSO (NetID + MFA). Access tokens last 5 minutes and
refresh tokens 30 minutes (single-use, rolling), so a run needs the browser
login window only when the previous run was more than ~30 minutes ago. After
login everything uses MyCase's REST API directly (the same calls the web
console makes):

  POST /api/v1/case/msc-gra/search                          case list (closed)
  GET  /api/v1/tudelft/document/msc-gra/{uuid}/tab/project  title, grade, ...
  GET  /mycase/api/v1/files/?caseid={uuid}&category=...     uploaded files
  GET  /mycase/api/v1/files/{id}/download/?caseid={uuid}    file content

Outputs:
  theses/<student number> <name>.pdf   newest PDF from the "Final
                                       Deliverables" (finalisation) section;
                                       proposals, plans and presentations
                                       are ignored unless no final PDF exists
  theses_index.csv                     one row per finished case: student,
                                       dates, thesis title, grade, linked
                                       file, academic year (Sep-Aug)

Usage:
  PYTHONPATH="." python scripts/0_download_mycase.py
  PYTHONPATH="." python scripts/0_download_mycase.py --limit 2      # test run
  PYTHONPATH="." python scripts/0_download_mycase.py --no-download  # metadata only
  PYTHONPATH="." python scripts/0_download_mycase.py --probe        # dump API traffic
  PYTHONPATH="." python scripts/0_download_mycase.py --rename-existing
  PYTHONPATH="." python scripts/0_download_mycase.py --ongoing      # status=open cases
"""

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ORIGIN = "https://mycase.tudelft.nl"
TOKEN_URL = "https://auth.tudelft.nl/auth/realms/mycase/protocol/openid-connect/token"
CLIENT_ID = "mycase-console"
PROFILE_DIR = Path(__file__).resolve().parent.parent / "mycase_profile"
THESES_DIR = Path(__file__).resolve().parent.parent / "theses"
INDEX_CSV = Path(__file__).resolve().parent.parent / "theses_index.csv"
ONGOING_DIR = Path(__file__).resolve().parent.parent / "ongoing"
ONGOING_CSV = Path(__file__).resolve().parent.parent / "ongoing_index.csv"
PROBE_DIR = Path(__file__).resolve().parent.parent / "mycase_probe"
SESSION_FILE = Path(__file__).resolve().parent.parent / "mycase_session.json"

# File categories used by MyCase, in order of preference for the final thesis.
FILE_CATEGORIES = [
    "msc-gra-project-finalisation",  # "Final Deliverables" section
    "msc-gra-project-greenlight",
    "msc-gra-project-midterm",
    "msc-gra-project-kickoff",       # research plan / proposal
]
CATEGORY_LABEL = {
    "msc-gra-project-finalisation": "final",
    "msc-gra-project-greenlight": "greenlight",
    "msc-gra-project-midterm": "midterm",
    "msc-gra-project-kickoff": "proposal",
}

# Body of the console's case search, with the status filter set to finished.
SEARCH_BODY = {
    "documentDefinitionName": "msc-gra",
    "searchOperator": "AND",
    "assigneeFilter": "ALL",
    "statusFilter": ["closed"],
    "caseTagsFilter": [],
}

# Map the search API's column keys to our CSV columns via the app's own
# list-column titles (see /api/v1/case/msc-gra/list-column).
TITLE_TO_COLUMN = {
    "Student Name": "student_name", "Student Number": "student_number",
    "Faculty": "faculty", "Programme": "programme", "Track": "track",
    "Course Code": "course_code", "Phase": "phase",
    "Next Milestone": "next_milestone",
    "Responsible Supervisor": "supervisor", "Chair": "chair",
    "Created on": "created_on", "Last modified": "last_modified",
    "Status": "status", "ID": "case_id",
}

LIST_COLUMNS = list(TITLE_TO_COLUMN.values())

INDEX_COLUMNS = LIST_COLUMNS + [
    "case_uuid", "thesis_title", "grade", "presentation_date",
    "repository_link", "final_category", "final_upload_time",
    "final_upload_filename", "final_file_id", "local_filename",
    "academic_year", "downloaded_at",
]


def normalise_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name.strip())
    # The list sometimes repeats the name ("Firstname Middlename Firstname
    # Middlename Lastname", "Firstname Firstname Lastname"); collapse an
    # immediate doubling of the first part of the name.
    parts = name.split(" ")
    half = len(parts) // 2
    if len(parts) >= 3 and parts[:half] == parts[half:2 * half]:
        name = " ".join(parts[half:])
    return name


def local_pdf_name(student_number: str, student_name: str) -> str:
    stem = normalise_name(student_name).lower()
    stem = re.sub(r"[^\w\s-]", "", stem)
    return f"{student_number} {stem}.pdf"


def parse_dt(s: str):
    """Parse the API's date formats: 'dd-MM-yyyy HH:mm' and ISO."""
    s = s.strip()
    for fmt in ("%d-%m-%Y %H:%M", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def academic_year(dt: datetime) -> str:
    """TU Delft academic year runs 1 Sep - 31 Aug."""
    if dt.month >= 9:
        return f"{dt.year}/{dt.year + 1}"
    return f"{dt.year - 1}/{dt.year}"


class Tokens:
    """OIDC tokens with rolling refresh; persisted to mycase_session.json."""

    MAX_AGE_S = 240   # refresh before the 5-minute access token expires
    MAX_SESSION_S = 25 * 60  # refresh tokens expire after 30 minutes

    def __init__(self):
        self.data = None
        self.obtained_at = 0.0

    def update(self, token_response: dict):
        if token_response and token_response.get("access_token"):
            self.data = token_response
            self.obtained_at = time.time()
            self.save()

    def valid(self) -> bool:
        return (self.data is not None
                and time.time() - self.obtained_at < self.MAX_AGE_S)

    def usable(self) -> bool:
        return (self.data is not None
                and time.time() - self.obtained_at < self.MAX_SESSION_S)

    def save(self):
        if self.data:
            SESSION_FILE.write_text(json.dumps({
                "tokens": self.data, "obtained_at": self.obtained_at}))
            SESSION_FILE.chmod(0o600)

    @classmethod
    def try_load(cls) -> "Tokens":
        t = cls()
        try:
            raw = json.loads(SESSION_FILE.read_text())
            if time.time() - raw.get("obtained_at", 1e12) < t.MAX_SESSION_S:
                t.data = raw["tokens"]
                t.obtained_at = raw["obtained_at"]
        except Exception:
            pass
        return t

    def refresh(self) -> bool:
        """Refresh via the public client's refresh-token grant. The new
        tokens (including the next single-use refresh token) are saved
        immediately, so consecutive refreshes must never run in parallel."""
        rt = (self.data or {}).get("refresh_token")
        if not rt:
            return False
        try:
            r = requests.post(TOKEN_URL, data={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": rt,
            }, timeout=30)
            body = r.json()
            if r.status_code == 200 and body.get("access_token"):
                self.update(body)
                return True
        except Exception:
            pass
        return False

    def authorisation(self) -> str:
        return f"Bearer {self.data['access_token']}" if self.data else ""


def login_via_browser(tokens: Tokens, timeout_s: int = 600) -> None:
    """Open the MyCase console in a browser and let the user log in. The
    SPA's OIDC code exchange is captured by a response listener; the browser
    closes as soon as we hold a valid token."""
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=False,
            viewport={"width": 1280, "height": 900})
        page = context.pages[0] if context.pages else context.new_page()
        page.on("response", lambda resp: _capture_token(resp, tokens))
        page.goto(ORIGIN, wait_until="domcontentloaded")
        print("\n>>> Please complete the login (NetID + MFA) in the opened "
              "browser window if prompted. Waiting up to 10 minutes...\n",
              flush=True)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if tokens.valid():
                context.close()
                return
            page.wait_for_timeout(1000)
        context.close()
        raise RuntimeError("Login was not completed within 10 minutes.")


def _capture_token(resp, tokens: Tokens):
    if TOKEN_URL in resp.url:
        try:
            tokens.update(resp.json())
        except Exception:
            pass


class MyCase:
    """Requests-based API client with automatic token refresh."""

    def __init__(self, tokens: Tokens, probe=False):
        self.tokens = tokens
        self.probe = probe
        self.session = requests.Session()
        self._n = 0

    def _ensure_tokens(self):
        if not self.tokens.valid() and not self.tokens.refresh():
            raise RuntimeError(
                "Session expired (refresh token no longer valid). "
                "Re-run the script to log in again.")

    def _headers(self) -> dict:
        h = {"Accept": "application/json",
             "Authorization": self.tokens.authorisation()}
        return h

    def _get(self, url: str):
        self._ensure_tokens()
        r = self.session.get(url, headers=self._headers(), timeout=60)
        if self.probe:
            self._dump("GET", url, None, r)
        if r.status_code != 200:
            raise RuntimeError(f"GET {url} -> {r.status_code}: {r.text[:200]}")
        return r.json() if "application/json" in r.headers.get(
            "content-type", "") else r

    def _post_json(self, url: str, body: dict):
        self._ensure_tokens()
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        r = self.session.post(url, data=json.dumps(body), headers=headers,
                              timeout=60)
        if self.probe:
            self._dump("POST", url, body, r)
        if r.status_code != 200:
            raise RuntimeError(f"POST {url} -> {r.status_code}: {r.text[:200]}")
        return r.json()

    def _dump(self, method, url, req_body, resp):
        self._n += 1
        PROBE_DIR.mkdir(exist_ok=True)
        try:
            body = resp.json()
        except Exception:
            body = f"<{resp.headers.get('content-type', '?')} {resp.status_code}>"
        (PROBE_DIR / f"{time.strftime('%H%M%S')}_{self._n:03d}.json").write_text(
            json.dumps({"method": method, "url": url, "request": req_body,
                        "response": body}, indent=2, ensure_ascii=False)[:50000])

    # --- MyCase API -------------------------------------------------------

    def list_columns(self) -> dict:
        """Map search-API item keys to CSV columns using the app's config."""
        cols = self._get(f"{ORIGIN}/api/v1/case/msc-gra/list-column")
        mapping = {}
        for col in cols:
            csv_col = TITLE_TO_COLUMN.get(col.get("title", ""))
            if csv_col:
                mapping[col["key"]] = csv_col
        return mapping

    def search_cases(self, status: str = "closed") -> list:
        key_map = self.list_columns()
        body = dict(SEARCH_BODY)
        body["statusFilter"] = [status]
        cases, page_no = [], 0
        while True:
            url = (f"{ORIGIN}/api/v1/case/msc-gra/search"
                   f"?definitionName=msc-gra&page={page_no}&size=100&sort=createdOn,DESC")
            data = self._post_json(url, body)
            for row in data.get("content", []):
                case = {col: "" for col in LIST_COLUMNS}
                for item in row.get("items", []):
                    col = key_map.get(item.get("key"))
                    if col and item.get("value") is not None:
                        case[col] = str(item["value"])
                case["case_uuid"] = row.get("id", "")
                cases.append(case)
            total = data.get("totalElements", len(cases))
            print(f"  search page {page_no}: "
                  f"{len(data.get('content', []))} rows ({len(cases)}/{total})",
                  flush=True)
            if data.get("last", True) or not data.get("content"):
                break
            page_no += 1
        return cases

    def case_project_tab(self, case_uuid: str) -> dict:
        data = self._get(
            f"{ORIGIN}/api/v1/tudelft/document/msc-gra/{case_uuid}/tab/project")
        return data.get("content") or {}

    def case_files(self, case_uuid: str, category: str) -> list:
        data = self._get(
            f"{ORIGIN}/mycase/api/v1/files/?caseid={case_uuid}&category={category}")
        return data if isinstance(data, list) else []

    def download_file(self, case_uuid: str, file_id, dest: Path) -> bool:
        self._ensure_tokens()
        url = f"{ORIGIN}/mycase/api/v1/files/{file_id}/download/?caseid={case_uuid}"
        with self.session.get(url, headers=self._headers(), stream=True,
                              timeout=120) as r:
            if self.probe:
                self._dump("GET", url, None, r)
            if r.status_code != 200:
                print(f"    !! download {file_id} -> {r.status_code}", flush=True)
                return False
            first = next(r.iter_content(chunk_size=65536))
            if not first.startswith(b"%PDF"):
                print(f"    !! download {file_id} is not a PDF "
                      f"({first[:20]!r})", flush=True)
                return False
            with dest.open("wb") as f:
                f.write(first)
                for chunk in r.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
        return True


# Files that look like presentations, not the thesis document itself.
_NON_THESIS_RE = re.compile(
    r"presentation|slides?|poster|colloquium|defen[cs]e", re.I)

_REF_SECTION_RE = re.compile(r"^\s*(references|bibliography|literature)",
                             re.I | re.M)


def looks_like_thesis(path: Path) -> bool:
    """Cheap content check: a thesis has a reference section, slides don't.
    Returns True when the check is unavailable (no pdftotext) or on error,
    so it never blocks a download on its own."""
    try:
        r = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                           capture_output=True, timeout=120)
        return bool(_REF_SECTION_RE.search(r.stdout.decode("utf-8", "replace")))
    except Exception:
        return True


def pick_final_file(files_by_category: dict):
    """Newest PDF in the first category (preference order) that has one,
    ignoring presentation-like filenames unless nothing else exists."""
    first_any = None  # (label, file) fallback if only presentations exist
    for category in FILE_CATEGORIES:
        pdfs = [f for f in files_by_category.get(category, [])
                if str(f.get("name", "")).lower().endswith(".pdf")]
        if not pdfs:
            continue
        newest = max(pdfs, key=lambda f: f.get("upload_timestamp") or 0)
        if first_any is None:
            first_any = (CATEGORY_LABEL[category], newest)
        theses = [f for f in pdfs
                  if not _NON_THESIS_RE.search(str(f.get("name", "")))]
        if theses:
            newest = max(theses, key=lambda f: f.get("upload_timestamp") or 0)
            return CATEGORY_LABEL[category], newest
    return first_any


def pick_latest_file(files_by_category: dict):
    """Newest thesis-like PDF across all categories (ongoing cases: the
    most recent draft matters more than the category it was uploaded to)."""
    pdfs = [(CATEGORY_LABEL[cat], f)
            for cat, files in files_by_category.items() for f in files
            if str(f.get("name", "")).lower().endswith(".pdf")]
    if not pdfs:
        return None
    theses = [(c, f) for c, f in pdfs
              if not _NON_THESIS_RE.search(str(f.get("name", "")))]
    pool = theses or pdfs
    return max(pool, key=lambda cf: cf[1].get("upload_timestamp") or 0)


def process_case(mc: MyCase, case: dict, download: bool,
                 dest_dir: Path = THESES_DIR, ongoing: bool = False) -> None:
    content = mc.case_project_tab(case["case_uuid"])
    case["thesis_title"] = content.get("title", "")
    grade = content.get("grade")
    case["grade"] = "" if grade is None else str(grade)
    case["presentation_date"] = (content.get("presentationDetails") or {}).get("date", "")
    case["repository_link"] = content.get("repositoryLink", "")

    files_by_category = {}
    for category in FILE_CATEGORIES:
        try:
            files_by_category[category] = mc.case_files(case["case_uuid"], category)
        except Exception as e:
            print(f"    !! files({CATEGORY_LABEL[category]}): {e}", flush=True)
            files_by_category[category] = []

    picked = (pick_latest_file if ongoing else pick_final_file)(files_by_category)
    if picked:
        category_label, f = picked
        case["final_category"] = category_label
        case["final_upload_filename"] = f.get("name", "")
        case["final_upload_time"] = f.get("upload_date", "")
        case["final_file_id"] = f.get("id", "")
    else:
        case["final_category"] = case["final_upload_filename"] = ""
        case["final_upload_time"] = case["final_file_id"] = ""
        print("    !! no PDF found in any category", flush=True)

    target = local_pdf_name(case["student_number"], case["student_name"])
    case["local_filename"] = target
    dest = dest_dir / target
    if not download:
        case["downloaded_at"] = "present" if dest.exists() else "missing"
        return
    if dest.exists():
        case["downloaded_at"] = "present (skipped existing)"
        return
    if picked and mc.download_file(case["case_uuid"], f.get("id"), dest):
        case["downloaded_at"] = datetime.now().isoformat(timespec="seconds")
        if not looks_like_thesis(dest):
            print("    !! warning: downloaded PDF has no references section "
                  "-- it may be a slide deck; check other uploads in this "
                  "case", flush=True)
    else:
        case["local_filename"] = ""
        case["downloaded_at"] = "failed"


def write_index(cases: list, path: Path = INDEX_CSV) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=INDEX_COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(cases)
    print(f"\nWrote {path} ({len(cases)} rows)", flush=True)


def rename_existing(cases: list) -> None:
    """Rename old-style 'firstname lastname.pdf' files in theses/ to the new
    '<student number> <name>.pdf' convention using name matching. Existing
    targets are never overwritten (fresh downloads win)."""
    by_stem = {p.stem.strip().lower(): p for p in THESES_DIR.glob("*.pdf")}
    for case in cases:
        new = local_pdf_name(case["student_number"], case["student_name"])
        old = by_stem.get(normalise_name(case["student_name"]).lower())
        if old and old.name != new:
            if (THESES_DIR / new).exists():
                print(f"  target exists, leaving both: {old.name} / {new}",
                      flush=True)
            else:
                print(f"  rename: {old.name} -> {new}", flush=True)
                old.rename(THESES_DIR / new)
        elif not old:
            print(f"  no existing file matched: "
                  f"{normalise_name(case['student_name']).lower()}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--limit", type=int, default=None,
                    help="only process the first N cases (testing)")
    ap.add_argument("--no-download", action="store_true",
                    help="collect metadata only, skip PDF downloads")
    ap.add_argument("--rename-existing", action="store_true",
                    help="rename old-style theses/*.pdf to the new "
                         "'<student number> <name>.pdf' names via name matching")
    ap.add_argument("--probe", action="store_true",
                    help="dump API traffic to mycase_probe/ for debugging")
    ap.add_argument("--ongoing", action="store_true",
                    help="fetch status=open (in-progress) cases into ongoing/ "
                         "with metadata in ongoing_index.csv, instead of "
                         "closed cases into theses/")
    args = ap.parse_args()

    dest_dir = ONGOING_DIR if args.ongoing else THESES_DIR
    index_csv = ONGOING_CSV if args.ongoing else INDEX_CSV
    status = "open" if args.ongoing else "closed"
    dest_dir.mkdir(exist_ok=True)

    tokens = Tokens.try_load()
    if tokens.valid():
        print("Reusing session from mycase_session.json.", flush=True)
    elif tokens.usable() and tokens.refresh():
        print("Session refreshed from saved refresh token.", flush=True)
    else:
        print("Opening MyCase login...", flush=True)
        login_via_browser(tokens)

    mc = MyCase(tokens, probe=args.probe)
    cases = mc.search_cases(status=status)
    print(f"Collected {len(cases)} {status} cases.", flush=True)

    todo = cases[:args.limit] if args.limit else cases
    for idx, case in enumerate(todo, 1):
        name = normalise_name(case.get("student_name", "?"))
        num = case.get("student_number", "?")
        print(f"[{idx}/{len(todo)}] {name} ({num})", flush=True)
        try:
            process_case(mc, case, download=not args.no_download,
                         dest_dir=dest_dir, ongoing=args.ongoing)
            print(f"    title: {case['thesis_title'][:60]}", flush=True)
            print(f"    final ({case['final_category']}): "
                  f"{case['final_upload_time']} "
                  f"{case['final_upload_filename']}", flush=True)
            print(f"    file: {case['local_filename']} "
                  f"[{case['downloaded_at']}]", flush=True)
        except Exception as e:
            print(f"    !! error: {e}", flush=True)
            case["local_filename"] = ""
            case["downloaded_at"] = "error"

        up = parse_dt(case.get("final_upload_time", ""))
        case["academic_year"] = academic_year(up) if up else ""

    write_index(cases, index_csv)

    if args.rename_existing:
        print("\nRenaming existing files to new convention...", flush=True)
        rename_existing(cases)

    if args.limit:
        print(f"\n(limit was {args.limit}; rerun without --limit for all cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
