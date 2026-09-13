# -*- coding: utf-8 -*-
"""
src/simulator.py
----------------
Cash-flow simulation engine for the Buy or Wait? hackathon.

Implementation based on Canonical Monthly Recurring Schedule:
1. Category-level recurring expense schedule:
   - For each unique expense category, day_of_month = latest_settled_ev.event_date.day
   - amount = latest_settled_amount_in_category
   - In each forward month (M0, M1, M2): place expense on (year, month, min(day_of_month, last_day_of_month)).
2. Confirmed monthly salary on (year, month, min(salary_day_of_month, last_day_of_month)).
3. Explicit pending/scheduled non-recurring transactions where event_date >= request_date.
"""

from __future__ import annotations

import calendar
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from dateutil.relativedelta import relativedelta

log = logging.getLogger(__name__)


@dataclass
class SimulationResult:
    """Detailed result of a full simulation run."""
    start_balance: float
    min_balance:   float        # lowest point reached
    final_balance: float        # balance at end of window
    min_date:      date         # date of the lowest balance
    safe_headroom: float        # min_balance - minimum_balance_to_keep


_IRREGULAR_CREDIT_KEYWORDS = (
    "arrears", "bonus", "reimbursement", "one-time", "one time",
    "irregular", "refund", "reversal", "adjustment"
)


def _is_one_time_credit(event) -> bool:
    if getattr(event, "direction", "") != "credit":
        return False
    desc = (getattr(event, "description", "") or "").lower()
    return any(kw in desc for kw in _IRREGULAR_CREDIT_KEYWORDS)


class CashFlowSimulator:
    """
    Simulates user cash flow over [start_date, start_date + 90 days].
    """

    def __init__(
        self,
        start_balance: float,
        min_balance:   float,
        events,                        # List[FinancialEvent]
        start_date:    date,
        horizon_date:  Optional[date] = None,
    ) -> None:
        self.start_balance = start_balance
        self.min_balance   = min_balance
        self.start_date    = start_date
        self.horizon_date  = horizon_date or (start_date + timedelta(days=90))

        self._events = events
        self._base_cashflow: Dict[date, float] = self._build_cashflow()

    def _build_cashflow(self) -> Dict[date, float]:
        cf: Dict[date, float] = defaultdict(float)
        window_end = self.start_date + timedelta(days=90)

        # 1. Explicit pending debit events where use_date >= request_date
        for e in self._events:
            use_dt = e.settlement_date or e.event_date
            if self.start_date <= use_dt <= window_end and e.amount is not None:
                if e.status == "pending" and e.direction == "debit":
                    cf[use_dt] += e.amount

        # Build Month 0 (current), Month 1, Month 2
        req_y, req_m, req_d = self.start_date.year, self.start_date.month, self.start_date.day
        months = []
        y, m = req_y, req_m
        for _ in range(3):
            months.append((y, m))
            m += 1
            if m > 12:
                m = 1
                y += 1

        # 2. Active Bill Schedule: group historical settled debits before request_date by category
        by_cat = defaultdict(list)
        for e in self._events:
            if e.event_date < self.start_date and e.amount is not None:
                if e.direction == "debit" and e.status == "settled":
                    by_cat[e.category].append(e)

        for cat, cat_evs in by_cat.items():
            cat_evs.sort(key=lambda x: x.event_date)
            latest = cat_evs[-1]
            day_of_month = latest.event_date.day
            amt = abs(latest.amount)

            for idx, (py, pm) in enumerate(months):
                if idx == 0 and day_of_month < req_d:
                    continue  # already settled in current billing cycle
                last_day = calendar.monthrange(py, pm)[1]
                pdate = date(py, pm, min(day_of_month, last_day))
                if self.start_date <= pdate <= window_end:
                    cf[pdate] -= amt

        # 3. Salary Schedule
        salary_evs = [
            e for e in self._events
            if e.event_date < self.start_date
            and e.direction == "credit"
            and e.event_type in ("income", "salary")
            and not _is_one_time_credit(e)
        ]
        if salary_evs:
            salary_evs.sort(key=lambda x: x.event_date)
            latest_sal = salary_evs[-1]
            salary_day = latest_sal.event_date.day
            sal_amt = abs(latest_sal.amount)

            for idx, (py, pm) in enumerate(months):
                if idx == 0 and salary_day < req_d:
                    continue
                last_day = calendar.monthrange(py, pm)[1]
                pdate = date(py, pm, min(salary_day, last_day))
                if self.start_date <= pdate <= window_end:
                    cf[pdate] += sal_amt

        return cf

    def simulate(
        self,
        extra_payments: Optional[Schedule] = None,
        end_date:       Optional[date]     = None,
    ) -> SimulationResult:
        end = end_date or (self.start_date + timedelta(days=90))

        cf: Dict[date, float] = dict(self._base_cashflow)
        if extra_payments:
            for pdate, pamt in extra_payments:
                cf[pdate] = cf.get(pdate, 0.0) - abs(pamt)

        balance      = self.start_balance
        min_bal      = balance
        min_date     = self.start_date
        current      = self.start_date

        while current <= end:
            if current in cf:
                balance += cf[current]
                if balance < min_bal:
                    min_bal  = balance
                    min_date = current
            current += timedelta(days=1)

        return SimulationResult(
            start_balance = self.start_balance,
            min_balance   = min_bal,
            final_balance = balance,
            min_date      = min_date,
            safe_headroom = min_bal - self.min_balance,
        )

    def calculate_amount_safe_to_pay(
        self,
        requested_amount: float,
        end_date:         Optional[date] = None,
    ) -> float:
        # Find next salary date
        next_sal_date = None
        req_y, req_m, req_d = self.start_date.year, self.start_date.month, self.start_date.day

        salary_evs = [
            e for e in self._events
            if e.event_date < self.start_date
            and e.direction == "credit"
            and e.event_type in ("income", "salary")
            and not _is_one_time_credit(e)
        ]
        if salary_evs:
            salary_evs.sort(key=lambda x: x.event_date)
            sal_day = salary_evs[-1].event_date.day

            months = []
            y, m = req_y, req_m
            for _ in range(3):
                months.append((y, m))
                m += 1
                if m > 12:
                    m = 1
                    y += 1

            for idx, (py, pm) in enumerate(months):
                if idx == 0 and sal_day < req_d:
                    continue
                last_day = calendar.monthrange(py, pm)[1]
                sdate = date(py, pm, min(sal_day, last_day))
                if sdate >= self.start_date:
                    next_sal_date = sdate
                    break

        eval_end = end_date or ((next_sal_date - timedelta(days=1)) if next_sal_date else (self.start_date + timedelta(days=90)))
        if eval_end < self.start_date:
            eval_end = self.start_date

        result = self.simulate(end_date=eval_end)
        cushion = result.safe_headroom
        if cushion < 0:
            return 0.0
        safe = max(0.0, min(requested_amount, cushion))
        return round(safe, 2)

    def find_earliest_date_for_full_payment(
        self,
        requested_amount: float,
        search_window_days: int = 90,
    ) -> Optional[date]:
        test_date = self.start_date
        max_search_date = self.start_date + timedelta(days=search_window_days)
        window_end_date = self.start_date + timedelta(days=search_window_days)

        while test_date <= max_search_date:
            eval_end = max(window_end_date, test_date + timedelta(days=30))
            result = self.simulate(
                extra_payments=[(test_date, requested_amount)],
                end_date=eval_end,
            )
            if result.safe_headroom >= 0:
                return test_date
            test_date += timedelta(days=1)

        return None

    def is_schedule_safe(self, schedule: Schedule) -> bool:
        if not schedule:
            return False
        last_payment = max(d for d, _ in schedule)
        end = max(last_payment + timedelta(days=30), self.start_date + timedelta(days=90))
        result = self.simulate(extra_payments=schedule, end_date=end)
        return result.safe_headroom >= 0

    def project_balance_on(self, target_date: date) -> float:
        result = self.simulate(end_date=target_date)
        return result.final_balance
