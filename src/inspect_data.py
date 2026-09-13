# -*- coding: utf-8 -*-
"""
src/inspect_data.py
-------------------
Standalone verification script for the Buy or Wait? dataset.

Usage:
    python src/inspect_data.py          (from repo root)
    python inspect_data.py              (from src/)

Requirements:
    pip install pandas tabulate
"""

import os
import sys
from pathlib import Path

import pandas as pd

# Force UTF-8 output on Windows so box-drawing chars print cleanly
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf-8-sig"):
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

try:
    from tabulate import tabulate

    def _table(data, headers="keys", **kw):
        return tabulate(data, headers=headers, tablefmt="rounded_outline", **kw)
except ImportError:
    def _table(data, headers="keys", **kw):
        if isinstance(data, pd.DataFrame):
            return data.to_string(index=False)
        return str(data)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent   # src/ is one level below repo root
DATASET_DIR = REPO_ROOT / "dataset"
MEDIA_DIR = DATASET_DIR / "media" / "images"

CSV_FILES = [
    "financial_profiles.csv",
    "financial_events.csv",
    "exchange_rates.csv",
    "requests.csv",
    "sample_requests.csv",
    "request_payment_options.csv",
    "messages.csv",
    "images.csv",
    "output.csv",
]

DIVIDER = "=" * 80


def section(title: str) -> None:
    print(f"\n{DIVIDER}")
    print(f"  {title}")
    print(DIVIDER)


# ---------------------------------------------------------------------------
# 1. Load every CSV and print row counts, column names, sample values
# ---------------------------------------------------------------------------
def inspect_all_csvs() -> dict[str, pd.DataFrame]:
    section("1. OVERVIEW — All CSVs in dataset/")
    frames: dict[str, pd.DataFrame] = {}
    summary_rows = []

    for fname in CSV_FILES:
        fpath = DATASET_DIR / fname
        if not fpath.exists():
            print(f"  [MISSING] {fname}")
            summary_rows.append({"file": fname, "rows": "MISSING", "columns": "—"})
            continue

        df = pd.read_csv(fpath, low_memory=False)
        frames[fname] = df
        summary_rows.append(
            {
                "file": fname,
                "rows": len(df),
                "columns": len(df.columns),
                "col_names": ", ".join(df.columns.tolist()),
            }
        )

    # Summary table
    summary_df = pd.DataFrame(summary_rows)[["file", "rows", "columns"]]
    print("\n" + _table(summary_df))

    # Per-file detail: column names + 3 sample rows
    for fname, df in frames.items():
        print(f"\n{'- ' * 30}")
        print(f"  {fname}  |  columns: {list(df.columns)}")
        print(f"{'- ' * 30}")
        sample = df.head(3)
        print(_table(sample))

    return frames


# ---------------------------------------------------------------------------
# 2. Inspect sample_requests.csv for format and distinct values
# ---------------------------------------------------------------------------
SAMPLE_INSPECT_COLS = [
    "affordability_status",
    "recommended_payment_method",
    "payment_plan",
    "spending_changes_needed",
]


def inspect_sample_requests(frames: dict[str, pd.DataFrame]) -> None:
    section("2. SAMPLE REQUESTS — Format & Distinct Values")
    df = frames.get("sample_requests.csv")
    if df is None:
        print("  sample_requests.csv not loaded — skipping.")
        return

    print(f"\n  Total rows : {len(df)}")
    print(f"  Columns    : {list(df.columns)}\n")

    for col in SAMPLE_INSPECT_COLS:
        if col not in df.columns:
            print(f"  [MISSING COLUMN] {col}")
            continue

        distinct = df[col].dropna().unique().tolist()
        print(f"  -- {col} --")
        print(f"     distinct count : {len(distinct)}")
        for v in distinct:
            print(f"       • {v!r}")

        # For payment_plan: show all non-'none' values so the format is clear
        if col == "payment_plan":
            plans = df[col].dropna()
            plans = plans[plans.str.strip().str.lower() != "none"]
            if not plans.empty:
                print(f"\n     Sample non-none payment_plan values:")
                for p in plans.head(5).tolist():
                    print(f"       {p}")
        print()


# ---------------------------------------------------------------------------
# 3. Blank / NaN amount rows in financial_events.csv — cross-check images.csv
# ---------------------------------------------------------------------------
def inspect_blank_amounts(frames: dict[str, pd.DataFrame]) -> None:
    section("3. FINANCIAL EVENTS — Blank / NaN 'amount' Values")
    fe = frames.get("financial_events.csv")
    img = frames.get("images.csv")

    if fe is None:
        print("  financial_events.csv not loaded — skipping.")
        return

    if "amount" not in fe.columns:
        print("  Column 'amount' not found in financial_events.csv.")
        return

    blank_mask = fe["amount"].isna() | (fe["amount"].astype(str).str.strip() == "")
    blank_df = fe[blank_mask].copy()
    total_blank = len(blank_df)

    print(f"\n  Total rows in financial_events.csv  : {len(fe):,}")
    print(f"  Rows with blank / NaN amount         : {total_blank:,}")

    if total_blank == 0:
        print("  [OK] No blank amounts found.")
        return

    # Show a sample
    display_cols = [c for c in ["event_id", "event_type", "amount", "status", "description"] if c in blank_df.columns]
    print(f"\n  Sample rows (up to 10):")
    print(_table(blank_df[display_cols].head(10)))

    # Cross-check against images.csv
    if img is None:
        print("\n  images.csv not loaded — cannot cross-check event_ids.")
        return

    img_event_col = None
    for candidate in ["event_id", "related_event_id", "linked_event_id"]:
        if candidate in img.columns:
            img_event_col = candidate
            break

    if img_event_col is None:
        print(f"\n  images.csv columns: {list(img.columns)}")
        print("  Cannot find an event_id-like column in images.csv for cross-check.")
        return

    img_event_ids = set(img[img_event_col].dropna().astype(str).unique())
    blank_event_ids = set(blank_df["event_id"].dropna().astype(str).unique()) if "event_id" in blank_df.columns else set()

    matched = blank_event_ids & img_event_ids
    unmatched = blank_event_ids - img_event_ids

    print(f"\n  Blank-amount event_ids cross-checked against images.csv['{img_event_col}']:")
    print(f"    Found in images.csv     : {len(matched):,}  event_ids  -> {sorted(matched)[:10]}")
    print(f"    NOT in images.csv       : {len(unmatched):,}  event_ids  -> {sorted(unmatched)[:10]}")


# ---------------------------------------------------------------------------
# 4. Verify image files referenced in images.csv actually exist on disk
# ---------------------------------------------------------------------------
def verify_image_files(frames: dict[str, pd.DataFrame]) -> None:
    section("4. IMAGE FILE VERIFICATION — images.csv vs. dataset/media/images/")
    img = frames.get("images.csv")

    if img is None:
        print("  images.csv not loaded — skipping.")
        return

    print(f"\n  images.csv columns : {list(img.columns)}")
    print(f"  images.csv rows    : {len(img)}\n")

    # Find the column that holds image ids
    id_col = None
    for candidate in ["image_id", "id", "image_name", "filename"]:
        if candidate in img.columns:
            id_col = candidate
            break
    if id_col is None:
        # fall back to first column
        id_col = img.columns[0]
        print(f"  [WARN] No obvious image-id column; using first column: '{id_col}'")

    results = []
    for _, row in img.iterrows():
        raw_id = str(row[id_col]).strip()
        # Support both 'image_07' and bare '07' styles
        png_path = MEDIA_DIR / f"{raw_id}.png"
        exists = png_path.exists()
        results.append(
            {
                "image_id": raw_id,
                "expected_path": str(png_path.relative_to(REPO_ROOT)),
                "exists": "[OK]" if exists else "[MISS]",
            }
        )

    results_df = pd.DataFrame(results)
    present = results_df[results_df["exists"] == "[OK]"]
    missing = results_df[results_df["exists"] == "[MISS]"]

    print(_table(results_df))
    print(f"\n  [OK]     Present : {len(present)}")
    print(f"  [MISS]   Missing : {len(missing)}")
    if not missing.empty:
        print("\n  Missing files:")
        for _, r in missing.iterrows():
            print(f"    {r['expected_path']}")


# ---------------------------------------------------------------------------
# Final summary
# ---------------------------------------------------------------------------
def print_final_summary(frames: dict[str, pd.DataFrame]) -> None:
    section("SUMMARY")
    rows = []
    for fname in CSV_FILES:
        df = frames.get(fname)
        rows.append({
            "file": fname,
            "loaded": "[OK]" if df is not None else "[MISS]",
            "rows": len(df) if df is not None else "n/a",
            "cols": len(df.columns) if df is not None else "n/a",
        })
    print(_table(pd.DataFrame(rows)))
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    print(f"\n{'=' * 80}")
    print("  Buy or Wait?  —  Dataset Inspection Script")
    print(f"  Dataset dir : {DATASET_DIR}")
    print(f"  Media dir   : {MEDIA_DIR}")
    print(f"{'=' * 80}")

    if not DATASET_DIR.exists():
        print(f"\n[ERROR] dataset/ directory not found at {DATASET_DIR}")
        sys.exit(1)

    frames = inspect_all_csvs()
    inspect_sample_requests(frames)
    inspect_blank_amounts(frames)
    verify_image_files(frames)
    print_final_summary(frames)


if __name__ == "__main__":
    main()
