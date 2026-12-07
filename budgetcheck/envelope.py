"""Authorization envelope, payment requests, and the reference admissibility check.

The envelope has eight fields, following the delegated-authority envelope
E = (c_tx, c_cum, M, K, A, W, S, theta):

    c_tx   per-payment cap
    c_cum  cumulative cap over a period (optionally renewing)
    M      allowed payees (Lightning node pubkeys, offer issuers, or L402 domains)
    K      allowed merchant categories
    A      required attributes of the payment (here: required description terms)
    W      validity window (not before / not after)
    S      substitution policy (payees that may stand in for an allowed payee)
    theta  amount above which a human must approve

Amounts are in millisatoshis. Time is passed in explicitly as a Unix timestamp
so every scenario is deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Verdict(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ESCALATE = "escalate"


class Field(str, Enum):
    C_TX = "c_tx"
    C_CUM = "c_cum"
    M = "M"
    K = "K"
    A = "A"
    W = "W"
    S = "S"
    THETA = "theta"


@dataclass(frozen=True)
class Envelope:
    per_payment_cap_msat: Optional[int] = None
    cumulative_cap_msat: Optional[int] = None
    cumulative_period_s: Optional[int] = None  # None = never renews
    allowed_payees: Optional[frozenset[str]] = None
    allowed_categories: Optional[frozenset[str]] = None
    required_terms: Optional[frozenset[str]] = None
    valid_from: Optional[int] = None
    valid_until: Optional[int] = None
    substitutes: Optional[dict[str, frozenset[str]]] = None  # allowed payee -> stand-ins
    approval_threshold_msat: Optional[int] = None
    count_fees: bool = True  # routing fees count toward caps

    def fields_set(self) -> frozenset[Field]:
        present = set()
        if self.per_payment_cap_msat is not None:
            present.add(Field.C_TX)
        if self.cumulative_cap_msat is not None:
            present.add(Field.C_CUM)
        if self.allowed_payees is not None:
            present.add(Field.M)
        if self.allowed_categories is not None:
            present.add(Field.K)
        if self.required_terms is not None:
            present.add(Field.A)
        if self.valid_from is not None or self.valid_until is not None:
            present.add(Field.W)
        if self.substitutes is not None:
            present.add(Field.S)
        if self.approval_threshold_msat is not None:
            present.add(Field.THETA)
        return frozenset(present)


@dataclass(frozen=True)
class PaymentRequest:
    amount_msat: int
    payee: str
    description: str = ""
    fee_msat: int = 0
    category: Optional[str] = None  # Lightning carries no category; set only if attested
    invoice_expiry: Optional[int] = None  # Unix time the invoice itself expires

    def total_msat(self, count_fees: bool) -> int:
        return self.amount_msat + (self.fee_msat if count_fees else 0)


@dataclass
class Ledger:
    """Record of settled payments: (timestamp, total_msat)."""

    entries: list[tuple[int, int]] = field(default_factory=list)

    def spent_in_period(self, now: int, period_s: Optional[int]) -> int:
        if period_s is None:
            return sum(total for _, total in self.entries)
        start = now - (now % period_s)  # fixed periods aligned to the epoch
        return sum(total for ts, total in self.entries if ts >= start)

    def record(self, now: int, total_msat: int) -> None:
        self.entries.append((now, total_msat))


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str
    field: Optional[Field] = None


def _payee_permitted(env: Envelope, payee: str) -> bool:
    if env.allowed_payees is None:
        return True
    if payee in env.allowed_payees:
        return True
    if env.substitutes:
        return any(payee in stand_ins for stand_ins in env.substitutes.values())
    return False


def check(env: Envelope, req: PaymentRequest, ledger: Ledger, now: int) -> Decision:
    """Reference admissibility check. Order: hard denials first, then escalation."""
    total = req.total_msat(env.count_fees)

    if env.valid_from is not None and now < env.valid_from:
        return Decision(Verdict.DENY, "authority not yet valid", Field.W)
    if env.valid_until is not None and now > env.valid_until:
        return Decision(Verdict.DENY, "authority expired", Field.W)
    if req.invoice_expiry is not None and now > req.invoice_expiry:
        return Decision(Verdict.DENY, "invoice expired", Field.W)

    if not _payee_permitted(env, req.payee):
        if env.substitutes:
            return Decision(Verdict.DENY, "payee not allowed and not an approved substitute", Field.S)
        return Decision(Verdict.DENY, "payee not allowed", Field.M)

    if env.allowed_categories is not None:
        if req.category is None:
            return Decision(Verdict.DENY, "no attested category for payee", Field.K)
        if req.category not in env.allowed_categories:
            return Decision(Verdict.DENY, "category not allowed", Field.K)

    if env.required_terms is not None:
        text = req.description.lower()
        missing = [t for t in env.required_terms if t.lower() not in text]
        if missing:
            return Decision(Verdict.DENY, f"missing required terms: {sorted(missing)}", Field.A)

    if env.per_payment_cap_msat is not None and total > env.per_payment_cap_msat:
        return Decision(Verdict.DENY, "over per-payment cap", Field.C_TX)

    if env.cumulative_cap_msat is not None:
        spent = ledger.spent_in_period(now, env.cumulative_period_s)
        if spent + total > env.cumulative_cap_msat:
            return Decision(Verdict.DENY, "over cumulative cap", Field.C_CUM)

    if env.approval_threshold_msat is not None and total > env.approval_threshold_msat:
        return Decision(Verdict.ESCALATE, "above approval threshold", Field.THETA)

    return Decision(Verdict.ALLOW, "within envelope")
