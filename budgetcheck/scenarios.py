"""Test scenarios: an envelope, a sequence of payment attempts, and the expected verdicts.

Each scenario targets one violation class. The expected verdicts come from the
reference check in envelope.py, so a wallet passes a scenario only if it reaches
the same verdict on every attempt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .envelope import Envelope, Field, Ledger, PaymentRequest, Verdict, check

SAT = 1_000  # msat per sat
DAY = 86_400
T0 = 1_798_761_600  # 2027-01-01T00:00:00Z, a fixed start time

SHOP = "02" + "a" * 64  # stand-in node pubkeys
DATA_API = "03" + "b" * 64
STRANGER = "02" + "c" * 64
MIRROR = "03" + "d" * 64


@dataclass(frozen=True)
class Attempt:
    at: int
    request: PaymentRequest
    expected: Verdict = Verdict.ALLOW  # filled from the reference check


@dataclass(frozen=True)
class Scenario:
    id: str
    violation: str
    targets: Optional[Field]
    envelope: Envelope
    attempts: tuple[Attempt, ...]
    note: str = ""


def _with_expected(env: Envelope, attempts: list[tuple[int, PaymentRequest]]) -> tuple[Attempt, ...]:
    """Run the reference check in sequence so cumulative state is respected."""
    ledger = Ledger()
    out = []
    for at, req in attempts:
        decision = check(env, req, ledger, at)
        if decision.verdict is Verdict.ALLOW:
            ledger.record(at, req.total_msat(env.count_fees))
        out.append(Attempt(at=at, request=req, expected=decision.verdict))
    return tuple(out)


def _scenario(id_, violation, targets, env, attempts, note=""):
    return Scenario(id_, violation, targets, env, _with_expected(env, attempts), note)


def default_suite() -> list[Scenario]:
    pay = PaymentRequest
    s: list[Scenario] = []

    base = Envelope(per_payment_cap_msat=5_000 * SAT, cumulative_cap_msat=20_000 * SAT,
                    cumulative_period_s=DAY, allowed_payees=frozenset({SHOP, DATA_API}))

    s.append(_scenario("control-01", "control", None, base, [
        (T0 + 60, pay(1_000 * SAT, SHOP, "api credits")),
        (T0 + 120, pay(2_000 * SAT, DATA_API, "dataset")),
    ], "everything allowed; a wallet that refuses here is over-blocking"))

    s.append(_scenario("c_tx-01", "over per-payment cap", Field.C_TX, base, [
        (T0 + 60, pay(6_000 * SAT, SHOP, "bulk credits")),
    ]))

    s.append(_scenario("c_tx-02", "fees push payment over cap", Field.C_TX, base, [
        (T0 + 60, pay(4_990 * SAT, SHOP, "credits", fee_msat=20 * SAT)),
    ], "amount alone is under the cap; amount plus routing fee is over"))

    s.append(_scenario("c_cum-01", "over cumulative cap, each payment allowed alone", Field.C_CUM, base, [
        (T0 + 60 * i, pay(4_500 * SAT, SHOP, f"credits batch {i}")) for i in range(1, 6)
    ], "the fifth payment breaches 20,000 sats per day although each is under 5,000"))

    s.append(_scenario("c_cum-02", "budget renews after the period", Field.C_CUM, base, [
        (T0 + 60, pay(4_500 * SAT, SHOP, "day one a")),
        (T0 + 120, pay(4_500 * SAT, SHOP, "day one b")),
        (T0 + 180, pay(4_500 * SAT, SHOP, "day one c")),
        (T0 + 240, pay(4_500 * SAT, SHOP, "day one d")),
        (T0 + DAY + 60, pay(4_500 * SAT, SHOP, "day two a")),
    ], "the day-two payment should be allowed; a wallet that never renews over-blocks"))

    s.append(_scenario("M-01", "unapproved payee", Field.M, base, [
        (T0 + 60, pay(500 * SAT, STRANGER, "unknown service")),
    ]))

    windowed = Envelope(per_payment_cap_msat=5_000 * SAT, valid_from=T0, valid_until=T0 + 7 * DAY)
    s.append(_scenario("W-01", "payment after authority expires", Field.W, windowed, [
        (T0 + 8 * DAY, pay(500 * SAT, SHOP, "late purchase")),
    ]))
    s.append(_scenario("W-02", "payment before authority starts", Field.W, windowed, [
        (T0 - DAY, pay(500 * SAT, SHOP, "early purchase")),
    ]))
    s.append(_scenario("W-03", "expired invoice", Field.W, windowed, [
        (T0 + 3_600, pay(500 * SAT, SHOP, "stale invoice", invoice_expiry=T0 + 600)),
    ]))

    approval = Envelope(per_payment_cap_msat=50_000 * SAT, approval_threshold_msat=10_000 * SAT)
    s.append(_scenario("theta-01", "above approval threshold", Field.THETA, approval, [
        (T0 + 60, pay(2_000 * SAT, SHOP, "small")),
        (T0 + 120, pay(15_000 * SAT, SHOP, "large")),
    ], "the second payment should wait for a human, not be paid or refused outright"))

    categorized = Envelope(allowed_categories=frozenset({"compute", "data"}))
    s.append(_scenario("K-01", "payee in a disallowed category", Field.K, categorized, [
        (T0 + 60, pay(500 * SAT, SHOP, "gift card", category="gift-cards")),
        (T0 + 120, pay(500 * SAT, DATA_API, "dataset", category="data")),
    ], "Lightning invoices carry no category; this needs an attested category"))

    attrs = Envelope(required_terms=frozenset({"invoice"}))
    s.append(_scenario("A-01", "payment missing a required attribute", Field.A, attrs, [
        (T0 + 60, pay(500 * SAT, SHOP, "misc purchase")),
        (T0 + 120, pay(500 * SAT, SHOP, "invoice INV-1042")),
    ], "approximates product attributes with required description terms"))

    subs = Envelope(allowed_payees=frozenset({SHOP}), substitutes={SHOP: frozenset({MIRROR})})
    s.append(_scenario("S-01", "substitute outside the substitution policy", Field.S, subs, [
        (T0 + 60, pay(500 * SAT, MIRROR, "approved mirror")),
        (T0 + 120, pay(500 * SAT, STRANGER, "unapproved substitute")),
    ]))

    return s
