# -*- coding: utf-8 -*-
"""
src/calibrate_samples.py
------------------------
Calibration script to test simulator and optimizer against the ground-truth 
outputs in dataset/sample_requests.csv.
"""

import sys
from pathlib import Path
import pandas as pd
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.data_loader import DataLoader
from src.optimizer import evaluate_request

def run_calibration():
    dl = DataLoader(verbose=False)
    
    # Load ground truth from sample_requests.csv
    sample_csv = Path(__file__).resolve().parent.parent / "dataset" / "sample_requests.csv"
    if not sample_csv.exists():
        print("sample_requests.csv not found.")
        return
        
    df_samples = pd.read_csv(sample_csv)
    
    total = len(df_samples)
    matches = {
        'amount_safe_to_pay': 0,
        'affordability_status': 0,
        'recommended_payment_method': 0,
        'earliest_date_for_full_payment': 0,
        'spending_changes_needed': 0
    }
    
    diffs = []
    
    print(f"Running calibration on {total} sample requests...\n")
    
    for _, row in df_samples.iterrows():
        rid = str(row['request_id'])
        
        # Ground truth
        gt_safe = float(row.get('amount_safe_to_pay', 0) or 0)
        gt_status = str(row.get('affordability_status', ''))
        gt_method = str(row.get('recommended_payment_method', ''))
        gt_earliest = str(row.get('earliest_date_for_full_payment', ''))
        if gt_earliest == 'nan': gt_earliest = ''
        gt_changes = str(row.get('spending_changes_needed', ''))
        
        try:
            res = evaluate_request(rid, dl)
        except Exception as e:
            print(f"Error evaluating {rid}: {e}")
            continue
            
        # Comparisons
        safe_match = abs(res.amount_safe_to_pay - gt_safe) < 1.0  # Tolerate rounding
        status_match = res.affordability_status == gt_status
        method_match = res.recommended_payment_method == gt_method
        earliest_match = res.earliest_date_for_full_payment == gt_earliest
        changes_match = res.spending_changes_needed == gt_changes
        
        if safe_match: matches['amount_safe_to_pay'] += 1
        if status_match: matches['affordability_status'] += 1
        if method_match: matches['recommended_payment_method'] += 1
        if earliest_match: matches['earliest_date_for_full_payment'] += 1
        if changes_match: matches['spending_changes_needed'] += 1
        
        if not all([safe_match, status_match, method_match, earliest_match, changes_match]):
            diffs.append({
                'request_id': rid,
                'amount_safe_to_pay': f"{res.amount_safe_to_pay} (expected: {gt_safe})" if not safe_match else "OK",
                'affordability_status': f"{res.affordability_status} (expected: {gt_status})" if not status_match else "OK",
                'recommended_payment_method': f"{res.recommended_payment_method} (expected: {gt_method})" if not method_match else "OK",
                'earliest_date_for_full_payment': f"{res.earliest_date_for_full_payment} (expected: {gt_earliest})" if not earliest_match else "OK",
                'spending_changes_needed': f"{res.spending_changes_needed} (expected: {gt_changes})" if not changes_match else "OK"
            })

    # Print scorecard
    print("-" * 50)
    print("CALIBRATION SCORECARD")
    print("-" * 50)
    for k, v in matches.items():
        pct = (v / total) * 100 if total > 0 else 0
        print(f"{k:35}: {v}/{total} ({pct:.1f}%)")
        
    print("\n" + "-" * 50)
    print("MISMATCH DETAILS")
    print("-" * 50)
    for d in diffs:
        print(f"\nRequest: {d['request_id']}")
        for k, v in d.items():
            if k != 'request_id' and v != "OK":
                print(f"  {k:30}: {v}")

    # Deep dive into request_02 and request_03
    print("\n" + "=" * 50)
    print("DEEP DIVE: request_02 & request_03 Salary Timing")
    print("=" * 50)
    
    for rid in ['request_02', 'request_03']:
        print(f"\nAnalyzing {rid}:")
        req = dl.get_request(rid)
        p = dl.get_user_profile(req.user_id)
        evs = dl.get_user_events(req.user_id, cash_flow_only=True)
        
        salary_evs = [e for e in evs if e.direction == 'credit' and e.event_type in ('income', 'salary') and e.amount]
        salary_evs.sort(key=lambda e: e.event_date)
        
        print(f"  Request Date: {req.request_date}")
        print("  Recent Salary Credits:")
        for e in salary_evs[-5:]:
            print(f"    {e.event_date}: {e.amount:,.2f} ({e.description})")
            
        if len(salary_evs) >= 2:
            gaps = [(salary_evs[i+1].event_date - salary_evs[i].event_date).days for i in range(len(salary_evs)-1)]
            print(f"  Historical Salary Gaps (days): {gaps[-5:]}")
            
if __name__ == "__main__":
    run_calibration()
