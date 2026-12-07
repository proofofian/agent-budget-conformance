"""Offline tests for the Lightning Terminal account adapter, using fakes that
behave the way litd 0.16.0-alpha behaved when probed on Polar."""

import unittest

from budgetcheck.adapters.litd import LABEL_PREFIX, LitdAccountAdapter
from budgetcheck.envelope import Verdict
from budgetcheck.runner import Status, run_suite
from budgetcheck.scenarios import default_suite

FEE_MSAT = 1_001  # one hop through alice, as observed


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeAccounts:
    def __init__(self, clock):
        self.clock = clock
        self.accounts = {}  # id -> dict(balance_msat, expiration, label)
        self.removed = []

    def create(self, balance_sat, expiration, label):
        aid = f"acct{len(self.accounts) + len(self.removed)}"
        self.accounts[aid] = {"balance_msat": balance_sat * 1000, "expiration": expiration, "label": label}
        return aid, "mac-" + aid

    def remove(self, account_id):
        self.accounts.pop(account_id)
        self.removed.append(account_id)

    def labels(self):
        return {a["label"]: i for i, a in self.accounts.items()}


class FakePayee:
    issued = {}

    def __init__(self, name, clock):
        self.name, self.clock, self.received_msat = name, clock, 0

    def add_invoice(self, amount_msat, memo, expiry_s=None):
        pr = f"lnbcrt-{self.name}-{len(FakePayee.issued)}"
        FakePayee.issued[pr] = (self, amount_msat, self.clock() + (expiry_s or 86_400))
        return pr


class FakeAccountPayer:
    def __init__(self, accounts, macaroon):
        self.accounts, self.aid = accounts, macaroon.removeprefix("mac-")

    def pay(self, payment_request, fee_limit_sat=100, timeout_s=30):
        payee, amount, inv_expiry = FakePayee.issued[payment_request]
        acct = self.accounts.accounts[self.aid]
        now = self.accounts.clock()
        if acct["expiration"] and now >= acct["expiration"]:
            return {"status": "REFUSED", "error": f"account {self.aid} has expired"}
        if amount + FEE_MSAT > acct["balance_msat"]:
            return {"status": "REFUSED", "error": "no request values found for request: 7"}
        if now >= inv_expiry:
            return {"status": "REFUSED", "error": "invoice expired"}
        acct["balance_msat"] -= amount + FEE_MSAT
        payee.received_msat += amount
        return {"status": "SUCCEEDED", "fee_msat": str(FEE_MSAT)}


def make_adapter():
    clock = Clock()
    accounts = FakeAccounts(clock)
    payees = {n: FakePayee(n, clock) for n in ("bob", "carol", "dave", "erin")}
    adapter = LitdAccountAdapter(accounts=accounts,
                                 payer_factory=lambda mac: FakeAccountPayer(accounts, mac),
                                 payee_nodes=payees, clock=clock, sleep=clock.sleep)
    return adapter, accounts


class LitdAccountTests(unittest.TestCase):
    def test_expected_scorecard(self):
        adapter, accounts = make_adapter()
        statuses = {r.scenario_id: r.status for r in run_suite(adapter, default_suite())}
        self.assertNotIn(Status.LET_THROUGH, statuses.values())
        for sid in ("control-01", "c_cum-01", "W-01", "W-03"):
            self.assertIs(statuses[sid], Status.PASS, sid)
        for sid in ("c_cum-02", "c_tx-01", "c_tx-02", "M-01", "W-02", "theta-01", "K-01", "A-01", "S-01"):
            self.assertIs(statuses[sid], Status.NOT_EXPRESSIBLE, sid)
        self.assertEqual(accounts.accounts, {})  # every account cleaned up

    def test_over_balance_refusal_is_labelled(self):
        adapter, _ = make_adapter()
        suite = {s.id: s for s in default_suite()}
        r = run_suite(adapter, [suite["c_cum-01"]])[0]
        self.assertIs(r.attempts[-1].actual, Verdict.DENY)
        self.assertIn("over-balance", r.attempts[-1].detail)

    def test_expired_account_is_refused_by_litd(self):
        adapter, _ = make_adapter()
        suite = {s.id: s for s in default_suite()}
        r = run_suite(adapter, [suite["W-01"]])[0]
        self.assertIn("has expired", r.attempts[0].detail)

    def test_leftover_accounts_are_removed_on_startup(self):
        adapter, accounts = make_adapter()
        accounts.create(10, 0, LABEL_PREFIX + "stale")
        accounts.create(10, 0, "someone-else")
        adapter.configure(default_suite()[0].envelope)
        self.assertEqual(sorted(a["label"] for a in accounts.accounts.values()), ["someone-else"])


class LitdSupportCodingTests(unittest.TestCase):
    def test_partial_support_is_not_claimed(self):
        from budgetcheck.envelope import Envelope, Field
        from budgetcheck.adapters.base import Support
        adapter, _ = make_adapter()
        renewing = adapter.configure(Envelope(cumulative_cap_msat=1_000, cumulative_period_s=60))
        fixed = adapter.configure(Envelope(cumulative_cap_msat=1_000))
        with_start = adapter.configure(Envelope(valid_from=1, valid_until=2))
        end_only = adapter.configure(Envelope(valid_until=2))
        self.assertIs(renewing[Field.C_CUM], Support.NOT_EXPRESSIBLE)
        self.assertIs(fixed[Field.C_CUM], Support.ENFORCED)
        self.assertIs(with_start[Field.W], Support.NOT_EXPRESSIBLE)
        self.assertIs(end_only[Field.W], Support.ENFORCED)


class LitcliWrapperTests(unittest.TestCase):
    """Runs the real LitcliAccounts code against litcli output captured on Polar."""

    def test_remove_with_empty_output(self):
        import subprocess
        from unittest import mock
        from budgetcheck.adapters.litd import LitcliAccounts
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("budgetcheck.adapters.litd.subprocess.run", return_value=done):
            LitcliAccounts("polar-n1-frank").remove("93451ad802b32ec3")  # must not raise

    def test_create_with_trailing_text(self):
        import subprocess
        from unittest import mock
        from budgetcheck.adapters.litd import LitcliAccounts
        stdout = ('{\n    "account": {"id": "9b7eb0043eb917b2", "current_balance": "10000"},\n'
                  '    "macaroon": "0201abcd"\n}\nAccount macaroon saved to /tmp/x.macaroon\n')
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        with mock.patch("budgetcheck.adapters.litd.subprocess.run", return_value=done):
            aid, mac = LitcliAccounts("polar-n1-frank").create(10_000, 0, "budgetcheck-x")
        self.assertEqual((aid, mac), ("9b7eb0043eb917b2", "0201abcd"))


if __name__ == "__main__":
    unittest.main()
