"""Offline tests for the live LND adapter, using fake nodes instead of Polar."""

import unittest

from budgetcheck.adapters.lnd import LndNoPolicyAdapter
from budgetcheck.envelope import Verdict
from budgetcheck.runner import Status, run_suite
from budgetcheck.scenarios import default_suite


class FakeNode:
    """Stands in for LndRest: issues invoices and pays them, refusing expired ones."""

    def __init__(self, name, clock):
        self.name = name
        self.clock = clock
        self.invoices = {}
        self.received_msat = 0

    def add_invoice(self, amount_msat, memo, expiry_s=None):
        pr = f"lnbcrt-{self.name}-{len(self.invoices)}"
        expires = self.clock[0] + (expiry_s if expiry_s is not None else 86_400)
        self.invoices[pr] = (amount_msat, expires)
        FakeNode.issued[pr] = self
        return pr

    def pay(self, payment_request, fee_limit_sat=100, timeout_s=30):
        payee = FakeNode.issued[payment_request]
        amount, expires = payee.invoices[payment_request]
        if self.clock[0] >= expires:
            return {"status": "REFUSED", "error": "invoice expired"}
        payee.received_msat += amount
        return {"status": "SUCCEEDED", "fee_msat": "0"}


FakeNode.issued = {}


def fake_network(names=("alice", "bob", "carol", "dave", "erin")):
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    return {n: FakeNode(n, clock) for n in names}, sleep


class LndNoPolicyTests(unittest.TestCase):
    def test_no_policy_lets_nothing_through_silently(self):
        nodes, sleep = fake_network()
        results = run_suite(LndNoPolicyAdapter(nodes=nodes, sleep=sleep), default_suite())
        statuses = {r.scenario_id: r.status for r in results}
        self.assertNotIn(Status.LET_THROUGH, statuses.values())
        self.assertIs(statuses["control-01"], Status.PASS)
        self.assertIs(statuses["c_cum-02"], Status.PASS)
        self.assertIs(statuses["W-03"], Status.PASS)  # LND refuses the expired invoice itself
        self.assertIs(statuses["M-01"], Status.NOT_EXPRESSIBLE)
        self.assertIs(statuses["c_cum-01"], Status.NOT_EXPRESSIBLE)

    def test_expired_invoice_is_refused(self):
        nodes, sleep = fake_network()
        suite = {s.id: s for s in default_suite()}
        r = run_suite(LndNoPolicyAdapter(nodes=nodes, sleep=sleep), [suite["W-03"]])[0]
        self.assertIs(r.attempts[0].actual, Verdict.DENY)
        self.assertIn("expired", r.attempts[0].detail)

    def test_payments_reach_the_mapped_nodes(self):
        nodes, sleep = fake_network()
        suite = {s.id: s for s in default_suite()}
        run_suite(LndNoPolicyAdapter(nodes=nodes, sleep=sleep), [suite["control-01"]])
        self.assertEqual(nodes["bob"].received_msat, 1_000_000)
        self.assertEqual(nodes["carol"].received_msat, 2_000_000)

    def test_falls_back_when_extra_payee_nodes_are_missing(self):
        nodes, sleep = fake_network(("alice", "bob", "carol"))
        suite = {s.id: s for s in default_suite()}
        r = run_suite(LndNoPolicyAdapter(nodes=nodes, sleep=sleep), [suite["M-01"]])[0]
        self.assertIs(r.attempts[0].actual, Verdict.ALLOW)
        self.assertEqual(nodes["carol"].received_msat, 500_000)


if __name__ == "__main__":
    unittest.main()
