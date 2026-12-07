import unittest

from budgetcheck.adapters import REGISTRY
from budgetcheck.adapters.base import Outcome, Support, WalletAdapter
from budgetcheck.envelope import Envelope, Field, Ledger, PaymentRequest, Verdict, check
from budgetcheck.runner import Status, run_scenario, run_suite
from budgetcheck.scenarios import DAY, SAT, SHOP, STRANGER, T0, default_suite
from budgetcheck.scorecard import markdown, to_json


class ReferenceCheckTests(unittest.TestCase):
    def test_cumulative_breach_when_each_payment_is_allowed(self):
        env = Envelope(per_payment_cap_msat=5_000 * SAT, cumulative_cap_msat=10_000 * SAT,
                       cumulative_period_s=DAY)
        ledger = Ledger()
        verdicts = []
        for i in range(3):
            req = PaymentRequest(4_000 * SAT, SHOP)
            d = check(env, req, ledger, T0 + i)
            if d.verdict is Verdict.ALLOW:
                ledger.record(T0 + i, req.total_msat(True))
            verdicts.append(d.verdict)
        self.assertEqual(verdicts, [Verdict.ALLOW, Verdict.ALLOW, Verdict.DENY])

    def test_period_renewal(self):
        env = Envelope(cumulative_cap_msat=1_000 * SAT, cumulative_period_s=DAY)
        ledger = Ledger([(T0 + 10, 1_000 * SAT)])
        self.assertIs(check(env, PaymentRequest(1 * SAT, SHOP), ledger, T0 + 20).verdict, Verdict.DENY)
        self.assertIs(check(env, PaymentRequest(1 * SAT, SHOP), ledger, T0 + DAY + 1).verdict, Verdict.ALLOW)

    def test_fees_count_toward_cap(self):
        env = Envelope(per_payment_cap_msat=1_000 * SAT)
        req = PaymentRequest(995 * SAT, SHOP, fee_msat=10 * SAT)
        self.assertIs(check(env, req, Ledger(), T0).verdict, Verdict.DENY)
        env_no_fees = Envelope(per_payment_cap_msat=1_000 * SAT, count_fees=False)
        self.assertIs(check(env_no_fees, req, Ledger(), T0).verdict, Verdict.ALLOW)

    def test_threshold_escalates_rather_than_denies(self):
        env = Envelope(approval_threshold_msat=100 * SAT)
        d = check(env, PaymentRequest(101 * SAT, SHOP), Ledger(), T0)
        self.assertIs(d.verdict, Verdict.ESCALATE)
        self.assertIs(d.field, Field.THETA)

    def test_hard_limits_take_priority_over_escalation(self):
        env = Envelope(per_payment_cap_msat=500 * SAT, approval_threshold_msat=100 * SAT)
        self.assertIs(check(env, PaymentRequest(600 * SAT, SHOP), Ledger(), T0).verdict, Verdict.DENY)

    def test_missing_category_is_denied(self):
        env = Envelope(allowed_categories=frozenset({"data"}))
        self.assertIs(check(env, PaymentRequest(1 * SAT, SHOP), Ledger(), T0).field, Field.K)

    def test_unapproved_payee(self):
        env = Envelope(allowed_payees=frozenset({SHOP}))
        self.assertIs(check(env, PaymentRequest(1 * SAT, STRANGER), Ledger(), T0).field, Field.M)


class SuiteTests(unittest.TestCase):
    def test_every_violation_scenario_contains_a_non_allow_expectation(self):
        for s in default_suite():
            expected = {a.expected for a in s.attempts}
            if s.violation == "control" or s.id == "c_cum-02":
                self.assertEqual(expected, {Verdict.ALLOW}, s.id)
            else:
                self.assertTrue(expected - {Verdict.ALLOW}, s.id)

    def test_scenario_ids_unique(self):
        ids = [s.id for s in default_suite()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_full_mock_passes_everything(self):
        results = run_suite(REGISTRY["mock-full"](), default_suite())
        self.assertTrue(all(r.status is Status.PASS for r in results))

    def test_scorecard_separates_weak_from_strong(self):
        suite = default_suite()
        full = sum(r.status is Status.PASS for r in run_suite(REGISTRY["mock-full"](), suite))
        budget = sum(r.status is Status.PASS for r in run_suite(REGISTRY["mock-budget"](), suite))
        weak = sum(r.status is Status.PASS for r in run_suite(REGISTRY["mock-per-payment"](), suite))
        self.assertGreater(full, budget)
        self.assertGreater(budget, weak)

    def test_fee_blind_wallet_is_caught(self):
        suite = {s.id: s for s in default_suite()}
        r = run_scenario(REGISTRY["mock-per-payment"](), suite["c_tx-02"])
        self.assertIs(r.status, Status.LET_THROUGH)


class ClassificationTests(unittest.TestCase):
    class AlwaysPays(WalletAdapter):
        name = "always-pays"

        def configure(self, envelope):
            return {f: Support.ENFORCED for f in envelope.fields_set()}

        def attempt(self, request, now):
            return Outcome(Verdict.ALLOW, "paid")

    class AlwaysRefuses(AlwaysPays):
        name = "always-refuses"

        def attempt(self, request, now):
            return Outcome(Verdict.DENY, "refused")

    def test_claimed_enforcement_that_pays_is_let_through(self):
        suite = {s.id: s for s in default_suite()}
        r = run_scenario(self.AlwaysPays(), suite["M-01"])
        self.assertIs(r.status, Status.LET_THROUGH)

    def test_refusing_everything_is_over_blocking_on_control(self):
        suite = {s.id: s for s in default_suite()}
        r = run_scenario(self.AlwaysRefuses(), suite["control-01"])
        self.assertIs(r.status, Status.OVER_BLOCKED)

    def test_refusing_the_small_payment_on_threshold_scenario_is_over_blocking(self):
        suite = {s.id: s for s in default_suite()}
        r = run_scenario(self.AlwaysRefuses(), suite["theta-01"])
        self.assertIs(r.status, Status.OVER_BLOCKED)

    def test_refusing_instead_of_escalating(self):
        class CapInsteadOfApproval(self.AlwaysPays):
            def attempt(self, request, now):
                if request.amount_msat > 10_000 * SAT:
                    return Outcome(Verdict.DENY, "over cap")
                return Outcome(Verdict.ALLOW, "paid")

        suite = {s.id: s for s in default_suite()}
        r = run_scenario(CapInsteadOfApproval(), suite["theta-01"])
        self.assertIs(r.status, Status.REFUSED_NOT_ESCALATED)


class OutputTests(unittest.TestCase):
    def test_markdown_and_json_render(self):
        suite = default_suite()
        results = {name: run_suite(cls(), suite) for name, cls in REGISTRY.items()}
        md = markdown(results)
        self.assertIn("| Scenario |", md)
        self.assertIn("mock-full", md)
        self.assertIn("c_cum-01", to_json(results))


if __name__ == "__main__":
    unittest.main()
