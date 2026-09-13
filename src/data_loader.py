# -*- coding: utf-8 -*-
"""
src/data_loader.py
------------------
Clean data loading layer for the Buy or Wait? hackathon.

Responsibilities:
  - Parse all CSVs into typed dataclasses.
  - Convert foreign-currency event amounts to the user's home currency using
    dated exchange rates (most-recent-on-or-before lookup).
  - Fill NaN event amounts from cache/extracted_image_amounts.json.
  - Parse messages for salary updates and cancellations; cache parsed actions.
  - Expose clean getter functions for the decision engine.

Usage:
    from src.data_loader import DataLoader
    dl = DataLoader()
    profile = dl.get_user_profile("user_01")
    events  = dl.get_user_events("user_01")
    ...
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
_SCRIPT_DIR  = Path(__file__).resolve().parent
_REPO_ROOT   = _SCRIPT_DIR.parent
_DATASET_DIR = _REPO_ROOT / "dataset"
_CACHE_DIR   = _REPO_ROOT / "cache"

_PROFILES_CSV     = _DATASET_DIR / "financial_profiles.csv"
_EVENTS_CSV       = _DATASET_DIR / "financial_events.csv"
_RATES_CSV        = _DATASET_DIR / "exchange_rates.csv"
_REQUESTS_CSV     = _DATASET_DIR / "requests.csv"
_SAMPLE_REQ_CSV   = _DATASET_DIR / "sample_requests.csv"
_PAY_OPTIONS_CSV  = _DATASET_DIR / "request_payment_options.csv"
_MESSAGES_CSV     = _DATASET_DIR / "messages.csv"

_IMG_CACHE_FILE   = _CACHE_DIR / "extracted_image_amounts.json"
_MSG_CACHE_FILE   = _CACHE_DIR / "parsed_messages.json"

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Statuses excluded from cash-flow forecasting
# ---------------------------------------------------------------------------
_EXCLUDE_STATUSES = frozenset({"cancelled", "failed", "pending_credit"})

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class UserProfile:
    user_id:                  str
    home_currency:            str
    available_balance:        float          # in home_currency
    minimum_balance_to_keep:  float          # in home_currency
    financial_priorities:     List[str]
    payment_methods:          List[str]      # methods the user will consider
    protect_categories:       List[str]      # never suggest stopping
    flexible_categories:      List[str]      # willing to reduce or stop
    max_installment_months:   Optional[int]  # None if installments not considered


@dataclass
class FinancialEvent:
    event_id:                str
    user_id:                 str
    event_date:              date
    settlement_date:         Optional[date]
    event_type:              str            # 'income', 'expense', 'transfer', ...
    description:             str
    category:                str
    direction:               str            # 'credit' | 'debit'
    # Signed amount in home_currency: positive = inflow, negative = outflow
    amount:                  Optional[float]
    original_currency:       str
    original_amount:         Optional[float]
    status:                  str
    flexibility:             str            # 'fixed' | 'flexible'
    is_flexible:             bool
    is_unrealized_investment: bool
    linked_event_id:         Optional[str]
    minimum_allowed_amount:  Optional[float]
    # Derived
    is_cash_flow_relevant:   bool           # False when excluded from forecasting


@dataclass
class UserRequest:
    request_id:              str
    user_id:                 str
    request_date:            date
    request_type:            str
    requested_amount:        float
    desired_completion_date: Optional[date]
    allows_partial_payment:  bool
    request_text:            str


@dataclass
class PaymentOption:
    payment_option_id:       str
    request_id:              str
    payment_method:          str
    payment_amount:          float
    number_of_payments:      int
    first_payment_date:      Optional[date]
    payment_frequency_days:  Optional[int]
    financing_fee:           float
    total_payable_amount:    float


@dataclass
class MessageAction:
    """Structured result of parsing a message."""
    message_id:       str
    user_id:          str
    related_event_id: Optional[str]
    action_type:      str          # 'salary_update' | 'cancellation' | 'no_action' | 'informational'
    new_amount:       Optional[float]
    effective_date:   Optional[date]
    currency:         Optional[str]
    raw_text:         str


# ---------------------------------------------------------------------------
# Helpers: parsing
# ---------------------------------------------------------------------------

def _parse_date(val) -> Optional[date]:
    if pd.isna(val) or val is None or str(val).strip() in ("", "nan", "NaT"):
        return None
    val = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    log.debug("Could not parse date: %r", val)
    return None


def _pipe_split(val, default: list | None = None) -> List[str]:
    """Split a pipe-delimited string; return default on null/empty."""
    if pd.isna(val) or not str(val).strip():
        return default or []
    return [s.strip() for s in str(val).split("|") if s.strip()]


def _safe_float(val, default: Optional[float] = None) -> Optional[float]:
    try:
        f = float(val)
        return f if pd.notna(f) else default
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Exchange rate lookup
# ---------------------------------------------------------------------------

class ExchangeRateIndex:
    """
    Fast lookup for currency pairs: given (from_currency, to_currency, on_date)
    return the rate from the most-recent row on or before that date.
    """

    def __init__(self, rates_csv: Path):
        df = pd.read_csv(rates_csv, parse_dates=["rate_date"])
        df["rate_date"] = pd.to_datetime(df["rate_date"]).dt.date
        df = df.sort_values("rate_date")
        # Group by pair -> list of (date, rate) sorted ascending
        self._index: Dict[tuple, list] = {}
        for (frm, to), grp in df.groupby(["from_currency", "to_currency"]):
            self._index[(frm, to)] = list(zip(grp["rate_date"], grp["rate"]))

    def get_rate(
        self,
        from_currency: str,
        to_currency:   str,
        on_date:       date,
    ) -> Optional[float]:
        """
        Return rate for the pair on the most-recent date <= on_date.
        Returns None if no applicable rate found.
        """
        if from_currency == to_currency:
            return 1.0

        pair = (from_currency, to_currency)
        if pair not in self._index:
            # Try inverse
            inv = (to_currency, from_currency)
            if inv in self._index:
                inv_rate = self._get_pair_rate(inv, on_date)
                return 1.0 / inv_rate if inv_rate else None
            # Try USD as bridge: from -> USD -> to
            return self._bridge_via_usd(from_currency, to_currency, on_date)

        return self._get_pair_rate(pair, on_date)

    def _get_pair_rate(self, pair: tuple, on_date: date) -> Optional[float]:
        entries = self._index[pair]
        # Binary-search for most-recent date <= on_date
        lo, hi = 0, len(entries) - 1
        result = None
        while lo <= hi:
            mid = (lo + hi) // 2
            if entries[mid][0] <= on_date:
                result = entries[mid][1]
                lo = mid + 1
            else:
                hi = mid - 1
        return result

    def _bridge_via_usd(
        self,
        from_currency: str,
        to_currency:   str,
        on_date:       date,
    ) -> Optional[float]:
        """Convert via USD as intermediate: from -> USD -> to."""
        usd = "USD"
        r1 = self._get_pair_rate((from_currency, usd), on_date) if (from_currency, usd) in self._index else None
        if r1 is None:
            inv1 = self._get_pair_rate((usd, from_currency), on_date) if (usd, from_currency) in self._index else None
            r1 = 1.0 / inv1 if inv1 else None

        r2 = self._get_pair_rate((usd, to_currency), on_date) if (usd, to_currency) in self._index else None
        if r2 is None:
            inv2 = self._get_pair_rate((to_currency, usd), on_date) if (to_currency, usd) in self._index else None
            r2 = 1.0 / inv2 if inv2 else None

        if r1 is not None and r2 is not None:
            return r1 * r2
        return None

    def convert(
        self,
        amount:        float,
        from_currency: str,
        to_currency:   str,
        on_date:       date,
    ) -> Optional[float]:
        """Convert amount; return None if rate unavailable."""
        if from_currency == to_currency:
            return amount
        rate = self.get_rate(from_currency, to_currency, on_date)
        if rate is None:
            log.warning(
                "No exchange rate for %s->%s on %s; amount left as-is.",
                from_currency, to_currency, on_date,
            )
            return None
        return amount * rate


# ---------------------------------------------------------------------------
# Message parser
# ---------------------------------------------------------------------------

# Patterns for Indonesian / English salary updates
_SALARY_AMOUNT_PATTERNS = [
    # "naik menjadi IDR 42750000"  /  "increased to IDR 42750000"
    re.compile(
        r"(?:naik\s+menjadi|increased\s+to|salary\s+(?:is|of|will\s+be)|monthly\s+pay\s+is|"
        r"monthly\s+salary\s+(?:has\s+increased\s+to|is)|confirmed.*?is|first\s+salary.*?is|"
        r"gaji.*?adalah|gaji.*?sebesar|gaji\s+pertama.*?sebesar|base\s+salary\s+is|"
        r"next\s+salary\s+is\s+reduced\s+to|salary\s+for.*?is|temporary\s+monthly\s+pay\s+is|"
        r"confirmed\s+salary\s+is|regular\s+salary.*?is)\s+"
        r"(?P<currency>[A-Z]{2,4})\s*(?P<amount>[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    # "Your salary of EUR 1485"
    re.compile(
        r"salary\s+of\s+(?P<currency>[A-Z]{2,4})\s*(?P<amount>[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    # "first salary will be EUR 2024"
    re.compile(
        r"salary\s+will\s+be\s+(?P<currency>[A-Z]{2,4})\s*(?P<amount>[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    # "Gaji pertama Anda sebesar IDR 30400000"
    re.compile(
        r"gaji\s+\S+\s+\S+\s+sebesar\s+(?P<currency>[A-Z]{2,4})\s*(?P<amount>[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
]

_EFFECTIVE_DATE_PATTERNS = [
    re.compile(r"berlaku\s+mulai\s+(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"applies?\s+(?:from|starting)\s+(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"(?:effective|starting|from|on)\s+(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"scheduled\s+(?:for|on)\s+(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"resumes?\s+on\s+(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"(?:credit|date)\s+(?:is|confirmed).*?(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),
    re.compile(r"(?P<dt>\d{4}-\d{2}-\d{2})", re.IGNORECASE),  # any ISO date as fallback
]

_CANCEL_PATTERNS = re.compile(
    r"(?:contract\s+has\s+ended|employment\s+has\s+ended|cancelled|dibatalkan|"
    r"terminated|subscription.*terminated|no\s+(?:off-season\s+)?income|"
    r"no\s+renewal|langganan\s+dibatalkan)",
    re.IGNORECASE,
)

# Patterns that indicate the message is informational only (no actionable change)
_INFORMATIONAL_PATTERNS = re.compile(
    r"(?:still\s+(?:pending|processing|being\s+investigated)|"
    r"not\s+yet\s+(?:reached|approved|confirmed)|"
    r"subject\s+to\s+(?:final|performance)|"
    r"can\s+change|unrealized|displayed\s+value|"
    r"matching\s+debit\s+and\s+credit|transfer\s+between)",
    re.IGNORECASE,
)


def _parse_message(row: pd.Series) -> MessageAction:
    """Parse a single message row into a MessageAction."""
    text = str(row.get("message_text", "") or "")
    uid  = str(row.get("user_id", ""))
    mid  = str(row.get("message_id", ""))
    eid  = row.get("related_event_id")
    related_event_id = None if pd.isna(eid) else str(eid)

    # --- Check: is it merely informational? ---
    if _INFORMATIONAL_PATTERNS.search(text):
        return MessageAction(
            message_id=mid, user_id=uid, related_event_id=related_event_id,
            action_type="informational", new_amount=None, effective_date=None,
            currency=None, raw_text=text,
        )

    # --- Check: cancellation / contract-ended ---
    if _CANCEL_PATTERNS.search(text):
        return MessageAction(
            message_id=mid, user_id=uid, related_event_id=related_event_id,
            action_type="cancellation", new_amount=None, effective_date=None,
            currency=None, raw_text=text,
        )

    # --- Check: salary / amount update ---
    new_amount: Optional[float] = None
    currency:   Optional[str]   = None

    for pat in _SALARY_AMOUNT_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                raw_amt = m.group("amount").replace(",", "")
                new_amount = float(raw_amt)
                currency   = m.group("currency").upper()
                break
            except (ValueError, IndexError):
                continue

    effective_date: Optional[date] = None
    for dpat in _EFFECTIVE_DATE_PATTERNS:
        dm = dpat.search(text)
        if dm:
            effective_date = _parse_date(dm.group("dt"))
            if effective_date:
                break

    if new_amount is not None:
        return MessageAction(
            message_id=mid, user_id=uid, related_event_id=related_event_id,
            action_type="salary_update", new_amount=new_amount,
            effective_date=effective_date, currency=currency, raw_text=text,
        )

    return MessageAction(
        message_id=mid, user_id=uid, related_event_id=related_event_id,
        action_type="no_action", new_amount=None, effective_date=None,
        currency=None, raw_text=text,
    )


# ---------------------------------------------------------------------------
# Main DataLoader class
# ---------------------------------------------------------------------------

class DataLoader:
    """
    Loads, converts, and indexes all dataset files.

    All data is loaded once at construction time and held in memory.
    Getter methods provide filtered, typed views.
    """

    def __init__(
        self,
        dataset_dir: Path = _DATASET_DIR,
        cache_dir:   Path = _CACHE_DIR,
        verbose:     bool = False,
    ) -> None:
        if verbose:
            logging.basicConfig(level=logging.DEBUG)
        else:
            logging.basicConfig(level=logging.WARNING)

        self._dataset_dir = dataset_dir
        self._cache_dir   = cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

        # Load exchange rates first (needed for event conversion)
        self._rates = ExchangeRateIndex(dataset_dir / "exchange_rates.csv")

        # Load image amounts cache
        self._image_amounts: Dict[str, Optional[float]] = self._load_image_amounts()

        # Parse messages → cache
        self._message_actions: List[MessageAction] = self._load_message_actions()

        # Profiles
        self._profiles: Dict[str, UserProfile] = self._load_profiles()

        # Events (converts currency, fills image amounts, applies message actions)
        self._events: Dict[str, List[FinancialEvent]] = self._load_events()

        # Requests (combined from requests.csv + sample_requests.csv)
        self._requests: Dict[str, UserRequest] = self._load_requests()

        # Payment options
        self._payment_options: Dict[str, List[PaymentOption]] = self._load_payment_options()

        log.info(
            "DataLoader ready: %d profiles, %d users with events, %d requests, %d payment option groups",
            len(self._profiles),
            len(self._events),
            len(self._requests),
            len(self._payment_options),
        )

    # ------------------------------------------------------------------
    # Internal loaders
    # ------------------------------------------------------------------

    def _load_image_amounts(self) -> Dict[str, Optional[float]]:
        if not _IMG_CACHE_FILE.exists():
            return {}
        try:
            with open(_IMG_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}

    def _load_message_actions(self) -> List[MessageAction]:
        """
        Parse messages.csv into MessageAction objects. Uses a JSON cache
        for deterministic re-runs; re-parses if the cache is missing.
        """
        if _MSG_CACHE_FILE.exists():
            try:
                with open(_MSG_CACHE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                actions = []
                for d in raw:
                    actions.append(MessageAction(
                        message_id       = d["message_id"],
                        user_id          = d["user_id"],
                        related_event_id = d.get("related_event_id"),
                        action_type      = d["action_type"],
                        new_amount       = d.get("new_amount"),
                        effective_date   = _parse_date(d.get("effective_date")),
                        currency         = d.get("currency"),
                        raw_text         = d.get("raw_text", ""),
                    ))
                return actions
            except Exception:
                pass

        # Parse fresh
        if not _MESSAGES_CSV.exists():
            return []

        df = pd.read_csv(_MESSAGES_CSV, low_memory=False)
        actions = [_parse_message(row) for _, row in df.iterrows()]

        # Save to cache
        serialisable = []
        for a in actions:
            serialisable.append({
                "message_id":       a.message_id,
                "user_id":          a.user_id,
                "related_event_id": a.related_event_id,
                "action_type":      a.action_type,
                "new_amount":       a.new_amount,
                "effective_date":   str(a.effective_date) if a.effective_date else None,
                "currency":         a.currency,
                "raw_text":         a.raw_text,
            })
        try:
            with open(_MSG_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(serialisable, f, indent=2, ensure_ascii=False)
        except OSError as e:
            log.warning("Could not write message cache: %s", e)

        return actions

    def _load_profiles(self) -> Dict[str, UserProfile]:
        df = pd.read_csv(_PROFILES_CSV, low_memory=False)
        profiles: Dict[str, UserProfile] = {}
        for _, row in df.iterrows():
            uid = str(row["user_id"])
            max_inst = row.get("max_installment_months")
            profiles[uid] = UserProfile(
                user_id                 = uid,
                home_currency           = str(row["home_currency"]),
                available_balance       = float(row["current_available_balance"]),
                minimum_balance_to_keep = float(row["minimum_balance_to_keep"]),
                financial_priorities    = _pipe_split(row.get("financial_priorities")),
                payment_methods         = _pipe_split(row.get("payment_methods_user_will_consider")),
                protect_categories      = _pipe_split(row.get("expense_categories_to_protect")),
                flexible_categories     = (
                    _pipe_split(row.get("expense_categories_user_is_willing_to_reduce"))
                    + _pipe_split(row.get("expense_categories_user_is_willing_to_stop"))
                ),
                max_installment_months  = (
                    int(max_inst) if pd.notna(max_inst) else None
                ),
            )
        return profiles

    def _load_events(self) -> Dict[str, List[FinancialEvent]]:
        df = pd.read_csv(_EVENTS_CSV, low_memory=False)

        # Build cancellation sets from message actions
        # Key: (user_id) → set of event_ids explicitly cancelled by messages
        cancelled_by_msg: Dict[str, set] = {}
        # Key: (user_id) → list of salary_update actions
        salary_updates: Dict[str, List[MessageAction]] = {}

        for action in self._message_actions:
            if action.action_type == "cancellation" and action.related_event_id:
                cancelled_by_msg.setdefault(action.user_id, set()).add(
                    action.related_event_id
                )
            elif action.action_type == "salary_update":
                salary_updates.setdefault(action.user_id, []).append(action)

        events_by_user: Dict[str, List[FinancialEvent]] = {}

        for _, row in df.iterrows():
            uid         = str(row["user_id"])
            event_id    = str(row["event_id"])
            orig_curr   = str(row.get("currency", "")).strip()
            orig_amount = _safe_float(row.get("amount"))

            # Fill from image cache if blank
            if orig_amount is None and event_id in self._image_amounts:
                orig_amount = self._image_amounts[event_id]

            direction = str(row.get("direction", "")).lower()
            status    = str(row.get("status", "")).lower()

            # Apply message-based cancellation
            if uid in cancelled_by_msg and event_id in cancelled_by_msg[uid]:
                status = "cancelled"

            ev_date    = _parse_date(row.get("event_date"))
            settle_date = _parse_date(row.get("settlement_date"))
            use_date   = settle_date or ev_date or date.today()

            # Convert to home currency
            profile    = self._profiles.get(uid)
            home_curr  = profile.home_currency if profile else orig_curr

            home_amount: Optional[float] = None
            if orig_amount is not None:
                if orig_curr and orig_curr != home_curr:
                    converted = self._rates.convert(orig_amount, orig_curr, home_curr, use_date)
                    home_amount = converted if converted is not None else orig_amount
                else:
                    home_amount = orig_amount

            # Sign: credits positive, debits negative
            if home_amount is not None and direction == "debit":
                home_amount = -abs(home_amount)
            elif home_amount is not None:
                home_amount = abs(home_amount)

            flexibility = str(row.get("flexibility", "")).lower()
            is_flex     = flexibility == "flexible"
            event_type  = str(row.get("event_type", "")).lower()

            # Unrealised investment detection
            is_unrealized = (
                event_type == "investment"
                and status in ("unrealized", "pending")
            )

            # Cash-flow relevance
            is_relevant = (
                status not in _EXCLUDE_STATUSES
                and not is_unrealized
            )

            ev = FinancialEvent(
                event_id                = event_id,
                user_id                 = uid,
                event_date              = ev_date or date.today(),
                settlement_date         = settle_date,
                event_type              = event_type,
                description             = str(row.get("description", "")),
                category                = str(row.get("category", "")),
                direction               = direction,
                amount                  = home_amount,
                original_currency       = orig_curr,
                original_amount         = orig_amount,
                status                  = status,
                flexibility             = flexibility,
                is_flexible             = is_flex,
                is_unrealized_investment= is_unrealized,
                linked_event_id         = (
                    None if pd.isna(row.get("linked_event_id"))
                    else str(row["linked_event_id"])
                ),
                minimum_allowed_amount  = _safe_float(row.get("minimum_allowed_amount")),
                is_cash_flow_relevant   = is_relevant,
            )
            events_by_user.setdefault(uid, []).append(ev)

        # Apply salary_update message actions:
        # For each user, find their recurring income events and update amount
        # for events whose event_date >= effective_date.
        for uid, updates in salary_updates.items():
            if uid not in events_by_user:
                continue
            for action in updates:
                if action.new_amount is None or not action.effective_date:
                    continue
                # Convert action amount to home currency if needed
                profile   = self._profiles.get(uid)
                home_curr = profile.home_currency if profile else None
                act_curr  = action.currency or home_curr
                target_amt = action.new_amount
                if home_curr and act_curr and act_curr != home_curr:
                    converted = self._rates.convert(
                        action.new_amount, act_curr, home_curr, action.effective_date
                    )
                    if converted is not None:
                        target_amt = converted

                for ev in events_by_user[uid]:
                    if (
                        ev.direction == "credit"
                        and ev.event_type in ("income", "salary")
                        and ev.event_date >= action.effective_date
                        and ev.status not in _EXCLUDE_STATUSES
                    ):
                        # Update amount (keep sign: income is positive)
                        ev.amount = abs(target_amt)

        return events_by_user

    def _load_requests(self) -> Dict[str, UserRequest]:
        """Load both requests.csv and sample_requests.csv."""
        frames = []
        for csv_path in [_REQUESTS_CSV, _SAMPLE_REQ_CSV]:
            if csv_path.exists():
                frames.append(pd.read_csv(csv_path, low_memory=False))

        if not frames:
            return {}

        df = pd.concat(frames, ignore_index=True)
        # De-duplicate by request_id (requests.csv wins over sample)
        df = df.drop_duplicates(subset="request_id", keep="first")

        requests: Dict[str, UserRequest] = {}
        for _, row in df.iterrows():
            rid = str(row["request_id"])
            requests[rid] = UserRequest(
                request_id              = rid,
                user_id                 = str(row["user_id"]),
                request_date            = _parse_date(row["request_date"]) or date.today(),
                request_type            = str(row.get("request_type", "")),
                requested_amount        = float(row.get("requested_amount", 0) or 0),
                desired_completion_date = _parse_date(row.get("desired_completion_date")),
                allows_partial_payment  = bool(row.get("allows_partial_payment", False)),
                request_text            = str(row.get("request_text", "")),
            )
        return requests

    def _load_payment_options(self) -> Dict[str, List[PaymentOption]]:
        if not _PAY_OPTIONS_CSV.exists():
            return {}
        df = pd.read_csv(_PAY_OPTIONS_CSV, low_memory=False)
        options_by_request: Dict[str, List[PaymentOption]] = {}
        for _, row in df.iterrows():
            rid = str(row["request_id"])
            opt = PaymentOption(
                payment_option_id      = str(row["payment_option_id"]),
                request_id             = rid,
                payment_method         = str(row["payment_method"]),
                payment_amount         = float(row.get("payment_amount", 0) or 0),
                number_of_payments     = int(row.get("number_of_payments", 1) or 1),
                first_payment_date     = _parse_date(row.get("first_payment_date")),
                payment_frequency_days = (
                    int(row["payment_frequency_days"])
                    if pd.notna(row.get("payment_frequency_days")) else None
                ),
                financing_fee          = float(row.get("financing_fee", 0) or 0),
                total_payable_amount   = float(row.get("total_payable_amount", 0) or 0),
            )
            options_by_request.setdefault(rid, []).append(opt)
        return options_by_request

    # ------------------------------------------------------------------
    # Public getters
    # ------------------------------------------------------------------

    def get_user_profile(self, user_id: str) -> Optional[UserProfile]:
        """Return the UserProfile for a given user_id, or None if not found."""
        return self._profiles.get(user_id)

    def get_user_events(
        self,
        user_id:         str,
        cash_flow_only:  bool = False,
    ) -> List[FinancialEvent]:
        """
        Return all FinancialEvents for a user.

        Parameters
        ----------
        user_id        : str
        cash_flow_only : If True, exclude events not relevant to cash-flow
                         forecasting (cancelled, failed, unrealized investments).
        """
        events = self._events.get(user_id, [])
        if cash_flow_only:
            events = [e for e in events if e.is_cash_flow_relevant]
        return events

    def get_requests(self) -> List[UserRequest]:
        """Return all UserRequest objects (requests.csv + sample_requests.csv)."""
        return list(self._requests.values())

    def get_request(self, request_id: str) -> Optional[UserRequest]:
        """Return a single UserRequest by ID."""
        return self._requests.get(request_id)

    def get_payment_options_for_request(self, request_id: str) -> List[PaymentOption]:
        """Return all PaymentOption objects for a given request_id."""
        return self._payment_options.get(request_id, [])

    def get_message_actions(self, user_id: Optional[str] = None) -> List[MessageAction]:
        """Return parsed message actions, optionally filtered by user_id."""
        if user_id is None:
            return self._message_actions
        return [a for a in self._message_actions if a.user_id == user_id]

    def get_all_profiles(self) -> Dict[str, UserProfile]:
        return dict(self._profiles)

    def get_exchange_rate(
        self,
        from_currency: str,
        to_currency:   str,
        on_date:       date,
    ) -> Optional[float]:
        """Expose rate lookup for the decision engine."""
        return self._rates.get_rate(from_currency, to_currency, on_date)


# ---------------------------------------------------------------------------
# __main__ demo
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    # Force UTF-8 output on Windows
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf-8-sig"):
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

    print("Loading DataLoader ...")
    dl = DataLoader(verbose=False)

    DEMO_REQUESTS = ["request_01", "request_02", "request_03"]

    for req_id in DEMO_REQUESTS:
        req = dl.get_request(req_id)
        if req is None:
            print(f"\n[{req_id}] NOT FOUND in any requests CSV")
            continue

        profile = dl.get_user_profile(req.user_id)
        if profile is None:
            print(f"\n[{req_id}] user {req.user_id} profile not found")
            continue

        all_events  = dl.get_user_events(req.user_id)
        cf_events   = dl.get_user_events(req.user_id, cash_flow_only=True)
        pay_opts    = dl.get_payment_options_for_request(req_id)
        msg_actions = dl.get_message_actions(req.user_id)
        actionable  = [a for a in msg_actions if a.action_type not in ("no_action", "informational")]

        credits  = [e for e in cf_events if e.direction == "credit" and e.amount is not None]
        debits   = [e for e in cf_events if e.direction == "debit"  and e.amount is not None]

        print("\n" + "=" * 65)
        print(f"  {req_id} | {req.request_type} | user: {req.user_id}")
        print("=" * 65)

        print(f"\n  --- User Profile ---")
        print(f"  Home currency        : {profile.home_currency}")
        print(f"  Available balance    : {profile.available_balance:>14,.2f} {profile.home_currency}")
        print(f"  Min balance to keep  : {profile.minimum_balance_to_keep:>14,.2f} {profile.home_currency}")
        print(f"  Spendable headroom   : {profile.available_balance - profile.minimum_balance_to_keep:>14,.2f} {profile.home_currency}")
        print(f"  Payment methods      : {', '.join(profile.payment_methods) or 'none'}")
        print(f"  Max installment mos  : {profile.max_installment_months}")
        print(f"  Flexible categories  : {', '.join(profile.flexible_categories) or 'none'}")
        print(f"  Protected categories : {', '.join(profile.protect_categories) or 'none'}")

        print(f"\n  --- Request ---")
        print(f"  Amount requested     : {req.requested_amount:>14,.2f}")
        print(f"  Request date         : {req.request_date}")
        print(f"  Desired completion   : {req.desired_completion_date}")
        print(f"  Allows partial pay   : {req.allows_partial_payment}")

        print(f"\n  --- Events ---")
        print(f"  Total events         : {len(all_events)}")
        print(f"  Cash-flow relevant   : {len(cf_events)}")
        print(f"  Credit events        : {len(credits)}")
        print(f"  Debit events         : {len(debits)}")
        if credits:
            print(f"  Latest income amt    : {credits[-1].amount:>14,.2f} {profile.home_currency}  ({credits[-1].description[:40]})")
        if debits:
            top_debits = sorted(debits, key=lambda e: abs(e.amount or 0), reverse=True)[:3]
            print(f"  Top 3 debits:")
            for d in top_debits:
                print(f"    {abs(d.amount or 0):>12,.2f}  {d.category:<20} {d.description[:35]}")

        print(f"\n  --- Payment Options ({len(pay_opts)}) ---")
        for opt in pay_opts:
            print(f"  [{opt.payment_method:<14}] {opt.number_of_payments}x {opt.payment_amount:>10,.2f}"
                  f"  | total={opt.total_payable_amount:>10,.2f} | fee={opt.financing_fee:>8,.2f}"
                  f"  | first={opt.first_payment_date}")

        if actionable:
            print(f"\n  --- Message Actions ({len(actionable)}) ---")
            for a in actionable:
                print(f"  [{a.action_type:<16}] amt={a.new_amount} {a.currency} from {a.effective_date}")
