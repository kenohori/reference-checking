#!/usr/bin/env python3
"""Run LLM refinement on all assessment files using import."""
import importlib.util
import sys
import time
from pathlib import Path
import concurrent.futures

# Import the module using importlib since it starts with a digit
spec = importlib.util.spec_from_file_location("llm_refine", "scripts/5_llm_refine.py")
llm_refine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(llm_refine)

from scripts.utils.config import get as config_get

model = config_get("llm.model")
base_url = config_get("llm.base_url")
api_key = config_get("llm.api_key")

assessment_dir = Path("assessments")
files = sorted(assessment_dir.glob("*.assessment.json"))

def process_one(f):
    name = f.name
    print(f"\n{'='*60}")
    print(f"[{name}] Starting...")
    print(f"{'='*60}")
    start = time.time()
    try:
        llm_refine.refine_assessment(
            f,
            model=model,
            base_url=base_url,
            api_key=api_key,
            dry_run=False,
            delay=0.5,
            debug=False,
        )
        elapsed = time.time() - start
        print(f"[{name}] OK ({elapsed:.0f}s)")
    except Exception as e:
        elapsed = time.time() - start
        print(f"[{name}] ERROR at {elapsed:.0f}s: {e}")
        import traceback
        traceback.print_exc()

# Process files in parallel
max_workers = 3  # 3 files in parallel (web search rate limits)
with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
    futures = {executor.submit(process_one, f): f for f in files}
    for future in concurrent.futures.as_completed(futures):
        try:
            future.result()
        except Exception as e:
            fname = futures[future].name
            print(f"  FAILED: {fname} - {e}")
