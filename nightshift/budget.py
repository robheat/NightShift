"""Allowance and cost math. Everything here errs on the side of spending less."""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Used when a run starts, between jobs and when deciding whether a job fits.
COST_SAFETY_FACTOR = 1.25  # worst-case estimates are padded by 25%


@dataclass
class Allowance:
    diem_left: object  # float or None (None = not staking)
    allocation: float
    currency: object
    can_consume: bool

    @classmethod
    def from_balance(cls, payload):
        balances = payload.get("balances") or {}
        diem = balances.get("diem")
        return cls(
            diem_left=None if diem is None else float(diem),
            allocation=float(payload.get("diemEpochAllocation") or 0.0),
            currency=payload.get("consumptionCurrency"),
            can_consume=bool(payload.get("canConsume")),
        )


def unsafe_reason(allowance):
    """Return why spending must not start, or None when DIEM is what gets spent."""
    if allowance.diem_left is None:
        return "this account has no staked DIEM allowance (balances.diem is empty)"
    if not allowance.can_consume:
        return "Venice says this account can't make requests right now"
    if allowance.currency != "DIEM":
        return (
            f"requests would be paid in {allowance.currency or 'an unknown currency'}, not DIEM, "
            "so Night Shift will not spend anything"
        )
    return None


def margin(allowance, margin_diem, margin_pct):
    return max(float(margin_diem), allowance.allocation * float(margin_pct))


def spendable(allowance, margin_diem, margin_pct):
    if allowance.diem_left is None:
        return 0.0
    return max(0.0, allowance.diem_left - margin(allowance, margin_diem, margin_pct))


def estimate_tokens(text):
    """Over-estimate on purpose: about 3 characters per token, plus overhead."""
    return int(math.ceil(len(text) / 3.0)) + 50


def model_prices(model_entry):
    """Return (input, output) DIEM per 1M tokens. Falls back to USD (1 DIEM = $1)."""
    pricing = (model_entry.get("model_spec") or {}).get("pricing") or {}
    out = []
    for side in ("input", "output"):
        p = pricing.get(side) or {}
        val = p.get("diem", p.get("usd"))
        if val is None:
            raise ValueError(f"model {model_entry.get('id')} has no {side} price")
        out.append(float(val))
    return tuple(out)


def worst_case_cost(prompt_tokens, max_completion_tokens, prices):
    p_in, p_out = prices
    raw = (prompt_tokens * p_in + max_completion_tokens * p_out) / 1_000_000
    return raw * COST_SAFETY_FACTOR


def actual_cost(usage, prices):
    p_in, p_out = prices
    usage = usage or {}
    return (int(usage.get("prompt_tokens") or 0) * p_in
            + int(usage.get("completion_tokens") or 0) * p_out) / 1_000_000


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def next_midnight_utc(now):
    now = now.astimezone(timezone.utc)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def next_reset(now, next_epoch_begins=None):
    parsed = parse_time(next_epoch_begins)
    if parsed and parsed > now:
        return parsed
    return next_midnight_utc(now)
