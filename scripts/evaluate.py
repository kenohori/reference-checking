#!/usr/bin/env python3
"""
Build a benchmark dataset and evaluate the reference verification pipeline.

Usage:
    # Build and save the dataset (no API calls):
    python scripts/evaluate.py --parsed-dir parsed/ --build-only --benchmark benchmark/dataset.json

    # Full evaluation with API lookups (slow):
    python scripts/evaluate.py --parsed-dir parsed/ --num-real 100 --num-mutated 50 --output benchmark/results.json

    # Re-evaluate from cached dataset:
    python scripts/evaluate.py --dataset benchmark/dataset.json --output benchmark/results.json

    # Include LLM refinement:
    python scripts/evaluate.py --dataset benchmark/dataset.json --llm-refine
"""

import argparse
import importlib.util
import json
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.utils.lookups import lookup_reference

from scripts.utils.config import get as config_get

# ── dynamic imports for digit-prefixed scripts ───────────────────────────


def _load_script(name):
    """Load a digit-prefixed script by filename (e.g. '5_llm_refine.py')."""
    path = Path(__file__).resolve().parent / name
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        return None
    return mod


_LLM_MODULE = _load_script("5_llm_refine.py")


# ── fake last names for author mutations ──────────────────────────────────

_REAL_LASTNAMES = [
    "Smith", "Jones", "Brown", "Garcia", "Miller", "Davis",
    "Wang", "Li", "Zhang", "Chen", "Liu", "Yang", "Huang", "Wu",
    "Taylor", "Wilson", "Moore", "Anderson", "Kim", "Park", "Lee",
    "Martin", "Jackson", "White", "Harris", "Clark", "Lewis", "Robinson",
    "Walker", "Hall", "Allen", "Young", "King", "Wright", "Hill",
]


# ── dataset construction ──────────────────────────────────────────────────


def collect_real_refs(parsed_dir):
    """Load all unique parsed refs from a directory of parsed JSON files."""
    refs = []
    seen_raw = set()
    for f in sorted(Path(parsed_dir).glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        for r in data.get("references", []):
            raw = r.get("raw", "")
            if raw and raw not in seen_raw:
                seen_raw.add(raw)
                refs.append(r)
    return refs


def mutate_ref(ref, mutation_type, rng):
    """Create a mutated copy of a reference as a hallucinated example."""
    ref = dict(ref)
    raw = ref.get("raw", "")

    if mutation_type == "doi":
        old = ref.get("doi")
        if old and "/" in old:
            prefix, suffix = old.rsplit("/", 1)
            new_suffix = suffix[:-1] + chr(ord(suffix[-1]) + 1) if suffix[-1].isalnum() else suffix + "x"
            new_doi = f"{prefix}/{new_suffix}"
            ref["doi"] = new_doi
            ref["raw"] = raw.replace(old, new_doi, 1)
        return ref

    if mutation_type == "year":
        if ref.get("year"):
            shift = rng.choice([-5, -3, 3, 5])
            new_year = ref["year"] + shift
            ref["year"] = new_year
            ref["raw"] = re.sub(r"\b" + str(ref["year"] - shift) + r"\b", str(new_year), raw, count=1)
        return ref

    if mutation_type == "author":
        authors = ref.get("authors_raw", "")
        if authors:
            m = re.match(r"([A-Z][a-z]+)", authors.strip())
            if m:
                old_last = m.group(1)
                candidates = [n for n in _REAL_LASTNAMES if n.lower() != old_last.lower()]
                new_last = rng.choice(candidates)
                ref["authors_raw"] = authors.replace(old_last, new_last, 1)
                ref["raw"] = raw.replace(old_last, new_last, 1)
        return ref

    if mutation_type == "title":
        title = ref.get("title", "")
        if title:
            words = title.split()
            if len(words) >= 3:
                idx = rng.randint(1, len(words) - 2)
                if len(words[idx]) > 4:
                    old_word = words[idx]
                    words[idx] = old_word[::-1]
                    ref["title"] = " ".join(words)
                    ref["raw"] = raw.replace(old_word, words[idx], 1)
        return ref

    if mutation_type == "all":
        if ref.get("doi"):
            ref = mutate_ref(ref, "doi", rng)
        ref = mutate_ref(ref, "year", rng)
        ref = mutate_ref(ref, "author", rng)
        return ref

    return ref


def build_dataset(parsed_dir, num_real=200, num_mutated=100, seed=42):
    """Build a benchmark dataset with ground truth labels."""
    rng = random.Random(seed)
    refs = collect_real_refs(parsed_dir)

    total_needed = num_real + num_mutated
    if len(refs) < total_needed:
        print(f"Warning: only {len(refs)} refs available, adjusting sample sizes")
        num_real = min(num_real, len(refs) // 2)
        num_mutated = min(num_mutated, len(refs) - num_real)

    real_sample = rng.sample(refs, num_real + num_mutated)
    real_entries = real_sample[:num_real]
    mutation_source = real_sample[num_real:]

    entries = []
    for ref in real_entries:
        entries.append({
            "ref": ref,
            "ground_truth": "CONFIRMED",
            "category": "real",
        })

    mutation_types = ["doi", "year", "author", "title", "all"]
    for i, ref in enumerate(mutation_source):
        mt = mutation_types[i % len(mutation_types)]
        original_raw = ref.get("raw", "")
        mutated = mutate_ref(ref, mt, rng)
        # Fallback if mutation was a no-op (e.g. ref had no DOI)
        if mutated.get("raw") == original_raw:
            for fallback in mutation_types:
                if fallback == mt:
                    continue
                mutated = mutate_ref(ref, fallback, rng)
                if mutated.get("raw") != original_raw:
                    mt = fallback
                    break
        entries.append({
            "ref": mutated,
            "ground_truth": "HALLUCINATED",
            "category": f"mutated_{mt}",
        })

    rng.shuffle(entries)
    return entries


# ── assessment (inlined from 4_assess_references.py) ─────────────────────


def _is_placeholder_author(authors_raw):
    if not authors_raw:
        return True
    a = authors_raw.strip().lower()
    placeholders = [
        "anonymous", "authors of that article", "unknown", "tbd",
        "to be determined", "n/a", "not specified", "placeholder",
    ]
    return any(p == a or a.startswith(p) for p in placeholders)


def _check_implausible(ref):
    flags = []
    raw = (ref.get("raw") or "").lower()
    title = (ref.get("title") or "").lower()
    if not ref.get("year"):
        flags.append("Missing publication year")
    if "..." in title or "[journal name]" in raw:
        flags.append("Contains placeholder text (..., [journal name])")
    if not ref.get("venue") and not ref.get("doi") and not ref.get("url"):
        flags.append("No venue, DOI, or URL available")
    return flags


def assess_reference(ref, index=0):
    """Heuristic assessment (mirrors 4_assess_references.py)."""
    lookup = ref.get("lookup", {})
    best = lookup.get("best_match") or {}
    lookups = lookup.get("lookups", [])

    found = lookup.get("overall_found", False)
    confidence = lookup.get("overall_confidence", "low")

    title = ref.get("title")
    year = ref.get("year")
    authors_raw = ref.get("authors_raw")

    reasons = []
    verdict = "unknown"

    is_placeholder = _is_placeholder_author(authors_raw)
    implausible_flags = _check_implausible(ref)

    if is_placeholder:
        reasons.append(f"Placeholder author: '{authors_raw}'")

    if not lookup.get("lookups"):
        verdict = "not_checked"
        reasons.append("No API lookups performed")
        if is_placeholder:
            verdict = "suspicious"
    elif is_placeholder:
        verdict = "suspicious"
        if found:
            reasons.append("API returned results but author is a placeholder")
        else:
            reasons.append("Not found and author is a placeholder")

    elif found and confidence == "high":
        verdict = "confirmed"
        reasons.append("Found with high confidence")
        title_score = best.get("title_score", 1.0)
        year_diff = best.get("year_diff", 0)
        author_match = best.get("author_match", True)
        if title_score < 0.7:
            reasons.append(f"Title differs (score: {title_score})")
            verdict = "suspicious"
        if not author_match:
            reasons.append("Author mismatch (first author or majority of authors not found)")
            verdict = "suspicious"
        if year_diff > 1:
            reasons.append(f"Year differs (diff: {year_diff})")

    elif found and confidence == "medium":
        title_score = best.get("title_score", 1.0)
        year_diff = best.get("year_diff", 0)
        author_match = best.get("author_match", True)
        mismatches = 0
        if title_score < 0.7:
            reasons.append(f"Title differs (score: {title_score})")
            mismatches += 1
        if not author_match:
            reasons.append("Author mismatch (first author or majority of authors not found)")
            mismatches += 1
        if year_diff > 1:
            reasons.append(f"Year differs (diff: {year_diff})")
        if mismatches >= 2:
            verdict = "suspicious"
            reasons.append("Multiple mismatches with matched record")
        elif mismatches == 1:
            verdict = "suspicious"
            reasons.append("Found with medium confidence but with mismatches")
        else:
            verdict = "confirmed"
            reasons.append("Found with medium confidence, all fields match")

    elif found and confidence == "low":
        verdict = "suspicious"
        reasons.append("Found but with low confidence match")

    elif found:
        verdict = "suspicious"
        reasons.append(f"Found but with unrecognised confidence: '{confidence}'")

    else:
        if implausible_flags:
            verdict = "suspicious"
            reasons.extend(implausible_flags)
        else:
            verdict = "suspicious"
            reasons.append("Not found in CrossRef or Semantic Scholar")

    if year and year > datetime.now().year + 1:
        reasons.append(f"Year {year} is in the future")
        if verdict != "suspicious":
            verdict = "suspicious"
    if title and len(title) < 10:
        reasons.append(f"Very short title ({len(title)} chars)")
        if verdict != "suspicious":
            verdict = "suspicious"

    return verdict


# ── LLM refinement evaluation ────────────────────────────────────────────


def _build_assessment(ref, heuristic_verdict):
    """Build a minimal assessment dict for the LLM prompt builder."""
    lookup = ref.get("lookup", {})
    best = lookup.get("best_match") or {}
    return {
        "verdict": heuristic_verdict,
        "lookup_found": lookup.get("overall_found", False),
        "lookup_confidence": lookup.get("overall_confidence", "low"),
        "title_score": best.get("title_score"),
        "author_score": best.get("author_score"),
        "year_diff": best.get("year_diff"),
    }


def evaluate_llm(entries, results, model, base_url, api_key,
                 delay=0.5, max_entries=None):
    """Run LLM refinement on evaluated entries.

    Updates entries in-place with llm_verdict and returns updated results.
    """
    if _LLM_MODULE is None:
        print("  LLM refinement unavailable (could not load 5_llm_refine.py)")
        return results

    build_prompt = _LLM_MODULE.build_prompt
    call_llm = _LLM_MODULE.call_llm

    if max_entries:
        entries = entries[:max_entries]
        results = results[:max_entries]

    total = len(entries)
    print(f"\nRunning LLM refinement on {total} entries ...")

    for i, (entry, result) in enumerate(zip(entries, results)):
        ref = entry["ref"]
        asc = _build_assessment(ref, result["verdict"])

        prompt = build_prompt(ref, asc)
        parsed, _ = call_llm(prompt, model, base_url, api_key)

        if parsed and parsed.get("verdict"):
            llm_v = parsed["verdict"].upper()
        else:
            llm_v = "UNKNOWN"

        result["llm_verdict"] = llm_v

        if (i + 1) % 10 == 0:
            print(f"  [{i+1}/{total}] LLM refined")

        if i < total - 1:
            time.sleep(delay)

    return results


def compute_llm_metrics(results):
    """3-class metrics: CONFIRMED / SUSPICIOUS / HALLUCINATED."""
    total = len(results)

    # Per-class counts
    classes = ["CONFIRMED", "SUSPICIOUS", "HALLUCINATED", "UNKNOWN"]
    matrix = {
        "CONFIRMED": {"CONFIRMED": 0, "SUSPICIOUS": 0, "HALLUCINATED": 0, "UNKNOWN": 0},
        "HALLUCINATED": {"CONFIRMED": 0, "SUSPICIOUS": 0, "HALLUCINATED": 0, "UNKNOWN": 0},
    }

    for r in results:
        gt = r["ground_truth"]
        pred = r.get("llm_verdict", r["verdict"]).upper()
        if gt in matrix and pred in matrix["CONFIRMED"]:
            matrix[gt][pred] += 1

    def safe_div(a, b):
        return a / b if b else 0.0

    per_class = {}
    for cls in classes:
        tp = matrix.get(cls, {}).get(cls, 0) if cls != "UNKNOWN" else 0
        fp_candidates = [
            matrix[gt].get(cls, 0)
            for gt in matrix
            if gt != cls
        ]
        fp = sum(fp_candidates)
        fn = (
            sum(matrix.get(cls, {}).values()) - matrix.get(cls, {}).get(cls, 0)
            if cls in matrix else 0
        )
        tn = total - tp - fp - fn
        prec = safe_div(tp, tp + fp)
        rec = safe_div(tp, tp + fn)
        per_class[cls] = {
            "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(safe_div(2 * prec * rec, prec + rec), 4),
        }

    macro_f1 = safe_div(
        sum(per_class[c]["f1"] for c in classes if c in per_class),
        sum(1 for c in classes if c in per_class and per_class[c]["tp"] + per_class[c]["fp"] + per_class[c]["fn"] > 0),
    )

    # Binary: hallucinated+suspicious vs confirmed (for heuristic comparison)
    bin_tp = matrix.get("HALLUCINATED", {}).get("SUSPICIOUS", 0) + matrix.get("HALLUCINATED", {}).get("HALLUCINATED", 0)
    bin_fp = matrix.get("CONFIRMED", {}).get("SUSPICIOUS", 0) + matrix.get("CONFIRMED", {}).get("HALLUCINATED", 0)
    bin_tn = matrix.get("CONFIRMED", {}).get("CONFIRMED", 0)
    bin_fn = matrix.get("HALLUCINATED", {}).get("CONFIRMED", 0)

    bin_prec = safe_div(bin_tp, bin_tp + bin_fp)
    bin_rec = safe_div(bin_tp, bin_tp + bin_fn)
    bin_f1 = safe_div(2 * bin_prec * bin_rec, bin_prec + bin_rec)

    return {
        "total": total,
        "confusion_matrix": matrix,
        "per_class": per_class,
        "macro_f1": round(macro_f1, 4),
        "binary": {
            "tp": bin_tp, "fp": bin_fp, "tn": bin_tn, "fn": bin_fn,
            "precision": round(bin_prec, 4),
            "recall": round(bin_rec, 4),
            "f1": round(bin_f1, 4),
        },
    }


def print_llm_results(metrics):
    """Print LLM refinement evaluation summary."""
    m = metrics["confusion_matrix"]
    print()
    print("=" * 60)
    print("  LLM Refinement — Evaluation Results")
    print("=" * 60)
    print(f"  Total: {metrics['total']:4d}")
    print()

    # 3-class confusion matrix
    print(f"  Confusion matrix (3-class):")
    print(f"                 ┌──────────────────────────────┐")
    print(f"                 │         Predicted             │")
    print(f"  ┌──────────────┬────────┬────────┬────────────┤")
    print(f"  │ Ground truth │  CONF  │  SUSP  │  HALL      │")
    print(f"  ├──────────────┼────────┼────────┼────────────┤")
    for gt in ["CONFIRMED", "HALLUCINATED"]:
        row = m.get(gt, {})
        print(f"  │ {gt:13s}│ {row.get('CONFIRMED', 0):6d} │ {row.get('SUSPICIOUS', 0):6d} │ {row.get('HALLUCINATED', 0):6d}  │")
    print(f"  └──────────────┴────────┴────────┴────────────┘")
    print()

    print(f"  Per-class F1:")
    for cls in ["CONFIRMED", "SUSPICIOUS", "HALLUCINATED"]:
        pc = metrics["per_class"].get(cls, {})
        print(f"    {cls:13s}: P={pc.get('precision', 0):.1%}  "
              f"R={pc.get('recall', 0):.1%}  "
              f"F1={pc.get('f1', 0):.1%}")
    print(f"  {'Macro F1':13s}:               {metrics['macro_f1']:.1%}")

    b = metrics["binary"]
    print()
    print(f"  Binary (flagged vs confirmed):")
    print(f"    Precision: {b['precision']:.1%}   Recall: {b['recall']:.1%}   F1: {b['f1']:.1%}")

    print("=" * 60)


# ── evaluation ────────────────────────────────────────────────────────────


def evaluate_entry(ref):
    """Run lookup + assessment on a single ref, mutating ref in place."""
    lookup_result = lookup_reference(ref)
    ref["lookup"] = lookup_result
    return assess_reference(ref)


def evaluate(entries, delay=1.0, max_entries=None):
    """Run the pipeline on benchmark entries."""
    if max_entries:
        entries = entries[:max_entries]

    results = []
    total = len(entries)

    for i, entry in enumerate(entries):
        ref = entry["ref"]
        verdict = evaluate_entry(ref)

        results.append({
            "ground_truth": entry["ground_truth"],
            "verdict": verdict,
            "category": entry.get("category", "unknown"),
            "title": (ref.get("title") or "")[:60],
            "authors_raw": ref.get("authors_raw") or "",
        })

        icon = "✓" if verdict == "confirmed" else "✗"
        abbr = entry["ground_truth"][0] + verdict[0]
        print(f"  [{i+1}/{total}] {icon} {abbr}  ({entry.get('category', '?'):16s}) {(ref.get('title') or '')[:50]}")

        if i < total - 1:
            time.sleep(delay)

    return results


def compute_metrics(results):
    """Compute evaluation metrics.

    The heuristic flags suspicious refs — we evaluate its ability
    to distinguish real (CONFIRMED) from fabricated (HALLUCINATED).
    """
    total = len(results)

    tp = sum(1 for r in results if r["ground_truth"] == "HALLUCINATED" and r["verdict"] == "suspicious")
    fp = sum(1 for r in results if r["ground_truth"] == "CONFIRMED" and r["verdict"] == "suspicious")
    tn = sum(1 for r in results if r["ground_truth"] == "CONFIRMED" and r["verdict"] == "confirmed")
    fn = sum(1 for r in results if r["ground_truth"] == "HALLUCINATED" and r["verdict"] == "confirmed")

    other = total - (tp + fp + tn + fn)

    def safe_div(a, b):
        return a / b if b else 0.0

    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    f1 = safe_div(2 * precision * recall, precision + recall)

    return {
        "total": total,
        "tp": tp, "fp": fp, "tn": tn, "fn": fn, "other": other,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "accuracy": round(safe_div(tp + tn, total), 4),
        "by_category": break_down(results),
        "confusion_matrix": {
            "confirmed_confirmed": tn,
            "confirmed_suspicious": fp,
            "hallucinated_confirmed": fn,
            "hallucinated_suspicious": tp,
        },
    }


def break_down(results):
    """Break down correct/wrong counts by category."""
    cats = {}
    for r in results:
        cat = r.get("category", "unknown")
        if cat not in cats:
            cats[cat] = {"total": 0, "correct": 0, "wrong": 0}
        cats[cat]["total"] += 1
        correct = (
            (r["ground_truth"] == "HALLUCINATED" and r["verdict"] == "suspicious")
            or (r["ground_truth"] == "CONFIRMED" and r["verdict"] == "confirmed")
        )
        if correct:
            cats[cat]["correct"] += 1
        else:
            cats[cat]["wrong"] += 1
    return cats


def print_results(metrics):
    """Print a formatted evaluation summary."""
    c = metrics["confusion_matrix"]
    print()
    print("=" * 60)
    print("  Heuristic Assessment — Evaluation Results")
    print("=" * 60)
    print(f"  Total:      {metrics['total']:4d}")
    print(f"  TP: {metrics['tp']:4d}   FP: {metrics['fp']:4d}")
    print(f"  TN: {metrics['tn']:4d}   FN: {metrics['fn']:4d}")
    if metrics["other"]:
        print(f"  Other: {metrics['other']:4d}  (not_checked / unknown verdicts)")
    print()
    print(f"  Precision:  {metrics['precision']:.1%}")
    print(f"  Recall:     {metrics['recall']:.1%}")
    print(f"  F1:         {metrics['f1']:.1%}")
    print(f"  Accuracy:   {metrics['accuracy']:.1%}")

    print()
    print(f"  Confusion matrix:")
    print(f"                 ┌─────────────┐")
    print(f"                 │ Predicted   │")
    print(f"  ┌──────────────┬──────┬──────┤")
    print(f"  │ Ground truth │ conf │ susp │")
    print(f"  ├──────────────┼──────┼──────┤")
    print(f"  │ CONFIRMED    │ {c['confirmed_confirmed']:4d} │ {c['confirmed_suspicious']:4d} │")
    print(f"  │ HALLUCINATED │ {c['hallucinated_confirmed']:4d} │ {c['hallucinated_suspicious']:4d} │")
    print(f"  └──────────────┴──────┴──────┘")

    bc = metrics.get("by_category", {})
    if bc:
        print()
        print(f"  By category:")
        for cat in sorted(bc):
            s = bc[cat]
            pct = s["correct"] / s["total"] * 100 if s["total"] else 0
            print(f"    {cat:20s}: {s['correct']:3d}/{s['total']:3d} ({pct:3.0f}%)")

    print("=" * 60)


# ── main ──────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Build a benchmark and evaluate the reference checking pipeline"
    )
    parser.add_argument("--parsed-dir", default="parsed",
                        help="Directory with parsed reference JSONs (default: parsed/)")
    parser.add_argument("--num-real", type=int, default=200,
                        help="Number of real refs to sample (default: 200)")
    parser.add_argument("--num-mutated", type=int, default=100,
                        help="Number of mutated refs to generate (default: 100)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Delay between lookups in seconds (default: 1.0)")
    parser.add_argument("--limit", type=int,
                        help="Limit entries for a quick test run")
    parser.add_argument("--output", "-o",
                        help="Save results to JSON file")
    parser.add_argument("--benchmark", "-b",
                        help="Load from or save benchmark dataset JSON")
    parser.add_argument("--build-only", action="store_true",
                        help="Build and save the dataset without running evaluation")
    parser.add_argument("--llm-refine", action="store_true",
                        help="Run LLM refinement on evaluated entries")
    parser.add_argument("--llm-delay", type=float, default=0.5,
                        help="Delay between LLM calls in seconds (default: 0.5)")
    args = parser.parse_args()

    # Build or load the dataset
    if args.benchmark and Path(args.benchmark).exists():
        print(f"Loading dataset from {args.benchmark}")
        with open(args.benchmark) as f:
            entries = json.load(f)
    else:
        print(f"Building dataset from {args.parsed_dir} ...")
        entries = build_dataset(args.parsed_dir, args.num_real, args.num_mutated, args.seed)
        n_confirmed = sum(1 for e in entries if e["ground_truth"] == "CONFIRMED")
        n_hallucinated = sum(1 for e in entries if e["ground_truth"] == "HALLUCINATED")
        print(f"  {len(entries)} entries ({n_confirmed} confirmed, {n_hallucinated} hallucinated)")

    # Save dataset if requested
    if args.benchmark and not Path(args.benchmark).exists():
        Path(args.benchmark).parent.mkdir(parents=True, exist_ok=True)
        Path(args.benchmark).write_text(json.dumps(entries, indent=2))
        print(f"  Dataset saved to {args.benchmark}")

    if args.build_only:
        return

    # Evaluate
    print(f"Evaluating {len(entries)} entries with {args.delay}s delay ...")
    t0 = time.time()
    results = evaluate(entries, delay=args.delay, max_entries=args.limit)
    elapsed = time.time() - t0
    metrics = compute_metrics(results)
    metrics["elapsed_seconds"] = round(elapsed, 1)
    print_results(metrics)

    # LLM refinement
    llm_metrics = None
    if args.llm_refine:
        model = config_get("llm.model", "gpt-4o-mini")
        base_url = config_get("llm.base_url", "https://api.openai.com/v1")
        api_key = config_get("llm.api_key")
        if not api_key:
            print("Error: LLM refinement requires an API key. "
                  "Add llm.api_key to config.local.json, or set OPENAI_API_KEY / LLM_API_KEY")
            sys.exit(1)
        results = evaluate_llm(
            entries, results,
            model=model,
            base_url=base_url,
            api_key=api_key,
            delay=args.llm_delay,
            max_entries=args.limit,
        )
        llm_metrics = compute_llm_metrics(results)
        print_llm_results(llm_metrics)

    # Save results
    if args.output:
        output = {
            "config": {
                "num_real": args.num_real,
                "num_mutated": args.num_mutated,
                "seed": args.seed,
                "delay": args.delay,
                "llm_refine": args.llm_refine,
                "model": args.model if args.llm_refine else None,
            },
            "metrics": metrics,
            "llm_metrics": llm_metrics,
            "results": results,
        }
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps(output, indent=2))
        print(f"Results saved to {args.output}")


if __name__ == "__main__":
    main()
