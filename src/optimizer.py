# -*- coding: utf-8 -*-
"""
src/optimizer.py
----------------
Decision and ranking engine for Buy or Wait.
Evaluates payment plans using a simulated cash flow and strict tie-breaker ranking.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.data_loader import DataLoader
from src.simulator import CashFlowSimulator

log = logging.getLogger(__name__)


@dataclass
class EvaluationResult:
    request_id: str
    amount_safe_to_pay: float
    affordability_status: str
    recommended_payment_method: str
    payment_plan: str
    earliest_date_for_full_payment: Optional[str]
    spending_changes_needed: str
    decision_explanation: str


@dataclass
class CandidatePlan:
    status: str
    method: str
    plan_str: str
    num_payments: int
    first_payment_date: str
    final_payment_date: str
    total_amount: float
    spending_changes: str
    payment_option_id: str


def generate_explanation(
    method: str,
    plan_str: str,
    min_keep: float,
    currency: str,
    safe_amt: float,
    req_amt: float,
    earliest_date: Optional[str]
) -> str:
    """Produce a concise explanation for the chosen plan."""
    if method == "full_payment":
        parts = plan_str.split(":")
        d = parts[0]
        return f"Pay {currency} {safe_amt:,.0f} today. This leaves at least {currency} {min_keep:,.0f} available."
    elif method == "partial_payment":
        return f"Pay {currency} {safe_amt:,.0f} today and the rest by {earliest_date}. Protects minimum balance of {currency} {min_keep:,.0f}."
    elif method == "installments":
        parts = plan_str.split("|")
        num = len(parts)
        first_date = parts[0].split(":")[0]
        amt = float(parts[0].split(":")[1])
        return f"Use {num} installments of {currency} {amt:,.2f}, starting {first_date}. This leaves at least {currency} {min_keep:,.0f} available."
    elif method == "wait":
        return f"Pay {currency} {req_amt:,.0f} in full on {earliest_date}. Paying earlier would take the balance below the {currency} {min_keep:,.0f} minimum."
    else:
        return f"Request is not affordable. Proceeding would breach the {currency} {min_keep:,.0f} minimum balance."


def evaluate_request(request_id: str, dl: DataLoader) -> EvaluationResult:
    req = dl.get_request(request_id)
    if not req:
        raise ValueError(f"Request {request_id} not found.")

    p = dl.get_user_profile(req.user_id)
    evs = dl.get_user_events(req.user_id, cash_flow_only=True)
    options = dl.get_payment_options_for_request(request_id)

    # Init simulator
    sim = CashFlowSimulator(
        start_balance=p.available_balance,
        min_balance=p.minimum_balance_to_keep,
        events=evs,
        start_date=req.request_date,
        horizon_date=req.desired_completion_date,
    )

    amount_safe_to_pay = sim.calculate_amount_safe_to_pay(req.requested_amount)
    earliest_full_date = sim.find_earliest_date_for_full_payment(req.requested_amount)
    earliest_str = str(earliest_full_date) if earliest_full_date else ""

    candidates: List[CandidatePlan] = []

    # 1. Full Payment
    if "full_payment" in p.payment_methods and amount_safe_to_pay >= req.requested_amount:
        candidates.append(CandidatePlan(
            status="affordable_now",
            method="full_payment",
            plan_str=f"{req.request_date}:{req.requested_amount}",
            num_payments=1,
            first_payment_date=str(req.request_date),
            final_payment_date=str(req.request_date),
            total_amount=req.requested_amount,
            spending_changes="none",
            payment_option_id="00_full"
        ))

    # 2. Partial Payment
    if ("partial_payment" in p.payment_methods and req.allows_partial_payment 
            and 0 < amount_safe_to_pay < req.requested_amount 
            and earliest_full_date 
            and (not req.desired_completion_date or earliest_full_date <= req.desired_completion_date)):
        second_payment = req.requested_amount - amount_safe_to_pay
        candidates.append(CandidatePlan(
            status="affordable_with_plan",
            method="partial_payment",
            plan_str=f"{req.request_date}:{amount_safe_to_pay}|{earliest_full_date}:{second_payment}",
            num_payments=2,
            first_payment_date=str(req.request_date),
            final_payment_date=str(earliest_full_date),
            total_amount=req.requested_amount,
            spending_changes="none",
            payment_option_id="01_partial"
        ))

    # 3. Installments
    if "installments" in p.payment_methods:
        for opt in options:
            if opt.payment_method == "installments":
                # Check max installment months
                if p.max_installment_months is not None and opt.payment_frequency_days:
                    months = opt.number_of_payments / (30.0 / opt.payment_frequency_days)
                    if months > p.max_installment_months:
                        continue
                
                if not opt.first_payment_date or not opt.payment_frequency_days:
                    continue

                # Generate schedule
                from datetime import timedelta
                schedule = []
                for k in range(opt.number_of_payments):
                    pdate = opt.first_payment_date + timedelta(days=k * opt.payment_frequency_days)
                    schedule.append((pdate, opt.payment_amount))
                
                if sim.is_schedule_safe(schedule):
                    plan_str = "|".join([f"{d}:{a}" for d, a in schedule])
                    candidates.append(CandidatePlan(
                        status="affordable_with_plan",
                        method="installments",
                        plan_str=plan_str,
                        num_payments=opt.number_of_payments,
                        first_payment_date=str(schedule[0][0]),
                        final_payment_date=str(schedule[-1][0]),
                        total_amount=opt.total_payable_amount,
                        spending_changes="none",
                        payment_option_id=opt.payment_option_id
                    ))

    # 4. Wait
    if "full_payment" in p.payment_methods and earliest_full_date:
        candidates.append(CandidatePlan(
            status="affordable_later",
            method="wait",
            plan_str=f"{earliest_full_date}:{req.requested_amount}",
            num_payments=1,
            first_payment_date=str(earliest_full_date),
            final_payment_date=str(earliest_full_date),
            total_amount=req.requested_amount,
            spending_changes="none",
            payment_option_id="99_wait"
        ))

    # 5. Evaluate Flexible Spending Changes
    # If full_payment is not affordable immediately, search flexible events to enable full_payment or installments
    flex_evs = [
        e for e in evs
        if e.direction == "debit"
        and e.category in p.flexible_categories
        and e.category not in p.protect_categories
        and e.flexibility in ("stoppable", "reducible", "reducible_or_stoppable")
    ]
    
    if flex_evs:
        # Build candidate action items per event
        action_items = []
        for fe in flex_evs:
            if fe.flexibility in ("stoppable", "reducible_or_stoppable"):
                action_items.append((fe.event_id, "stop", 0.0, f"stop:{fe.event_id}"))
            if fe.flexibility in ("reducible", "reducible_or_stoppable") and fe.minimum_allowed_amount is not None:
                amt_str = f"{fe.minimum_allowed_amount:.2f}".rstrip('0').rstrip('.')
                action_items.append((fe.event_id, "reduce", fe.minimum_allowed_amount, f"reduce_to:{fe.event_id}:{amt_str}"))

        # Test combinations (up to 3 actions)
        from itertools import combinations
        for k_actions in range(1, min(4, len(action_items) + 1)):
            for comb in combinations(action_items, k_actions):
                # Ensure at most one action per event_id in a combination
                event_ids = [item[0] for item in comb]
                if len(event_ids) != len(set(event_ids)):
                    continue

                action_str = "|".join([item[3] for item in comb])
                # Modify event amounts
                modified_evs = []
                mod_map = {item[0]: item[2] for item in comb}
                for e in evs:
                    if e.event_id in mod_map:
                        # Create modified event with reduced/stopped debit
                        new_amt = -abs(mod_map[e.event_id]) if mod_map[e.event_id] > 0 else 0.0
                        from dataclasses import replace
                        modified_evs.append(replace(e, amount=new_amt))
                    else:
                        modified_evs.append(e)

                sim_mod = CashFlowSimulator(
                    start_balance=p.available_balance,
                    min_balance=p.minimum_balance_to_keep,
                    events=modified_evs,
                    start_date=req.request_date,
                    horizon_date=req.desired_completion_date,
                )

                mod_safe = sim_mod.calculate_amount_safe_to_pay(req.requested_amount)
                if "full_payment" in p.payment_methods and mod_safe >= req.requested_amount:
                    candidates.append(CandidatePlan(
                        status="affordable_with_plan",
                        method="full_payment",
                        plan_str=f"{req.request_date}:{req.requested_amount}",
                        num_payments=1,
                        first_payment_date=str(req.request_date),
                        final_payment_date=str(req.request_date),
                        total_amount=req.requested_amount,
                        spending_changes=action_str,
                        payment_option_id="00_full_mod"
                    ))

    # Ranking logic
    if candidates:
        def rank_key(c: CandidatePlan):
            # 1. Complete by desired_completion_date (True=0, False=1)
            meets_deadline = 0
            if req.desired_completion_date and c.final_payment_date > str(req.desired_completion_date):
                meets_deadline = 1
            
            # 2. Require no spending changes (none=0, else=1)
            no_changes = 0 if c.spending_changes == "none" else 1

            # 3. Minimize total amount paid
            total = c.total_amount

            # 4. Start payment earlier
            start_date = c.first_payment_date

            # 5. Use fewer payments
            num_pay = c.num_payments

            # 6. Lowest payment_option_id
            pid = c.payment_option_id

            return (meets_deadline, no_changes, total, start_date, num_pay, pid)
        
        candidates.sort(key=rank_key)
        best = candidates[0]
        
        exp = generate_explanation(
            best.method, best.plan_str, p.minimum_balance_to_keep, p.home_currency,
            amount_safe_to_pay, req.requested_amount, earliest_str
        )

        return EvaluationResult(
            request_id=request_id,
            amount_safe_to_pay=amount_safe_to_pay,
            affordability_status=best.status,
            recommended_payment_method=best.method,
            payment_plan=best.plan_str,
            earliest_date_for_full_payment=earliest_str if earliest_str else "",
            spending_changes_needed=best.spending_changes,
            decision_explanation=exp
        )

    # Fallback
    return EvaluationResult(
        request_id=request_id,
        amount_safe_to_pay=amount_safe_to_pay,
        affordability_status="not_affordable",
        recommended_payment_method="not_recommended",
        payment_plan="none",
        earliest_date_for_full_payment=earliest_str if earliest_str else "",
        spending_changes_needed="none",
        decision_explanation=f"Request is not affordable. Proceeding would breach the {p.home_currency} {p.minimum_balance_to_keep:,.0f} minimum balance."
    )


if __name__ == '__main__':
    dl = DataLoader(verbose=False)
    for rid in ['request_01', 'request_02', 'request_03']:
        res = evaluate_request(rid, dl)
        print(f"--- {rid} ---")
        print(f"safe_to_pay: {res.amount_safe_to_pay}")
        print(f"status: {res.affordability_status}")
        print(f"method: {res.recommended_payment_method}")
        print(f"plan: {res.payment_plan}")
        print(f"earliest: {res.earliest_date_for_full_payment}")
        print(f"changes: {res.spending_changes_needed}")
        print(f"expl: {res.decision_explanation}\n")
