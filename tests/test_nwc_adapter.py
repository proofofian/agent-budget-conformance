"""Offline tests for the NWC (Alby Hub) adapter, using fakes for the hub, the
NWC client and the payee nodes."""

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from budgetcheck.adapters.nwc import (NAME_PREFIX, NodeNwcPayer, NwcAlbyHubAdapter,
                                      renewal_for, with_relay)
from budgetcheck.envelope import Verdict
from budgetcheck.polar import PolarError
from budgetcheck.runner import Status, run_suite
from budgetcheck.scenarios import DAY, default_suite

FEE_MSAT = 1_000


class Clock:
    def __init__(self):
        self.t = 2_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeHub:
    """Stands in for AlbyHubApps; also enforces each connection's budget and expiry."""

    def __init__(self, clock):
        self.clock = clock
        self.apps = {}  # pubkey -> dict
        self.deleted = []

    def create(self, name, budget_sat, renewal, expires_at):
        pk = f"pk{len(self.apps) + len(self.deleted)}"
        self.apps[pk] = {"name": name, "budget_msat": budget_sat * 1000, "used_msat": 0,
                         "renewal": renewal, "expires": expires_at}
        return pk, f"nostr+walletconnect://wallet?relay=ws%3A%2F%2Fhost.docker.internal%3A7000&secret={pk}"

    def delete(self, pk):
        self.apps.pop(pk)
        self.deleted.append(pk)

    def names(self):
        return {a["name"]: pk for pk, a in self.apps.items()}


class FakePayee:
    issued = {}

    def __init__(self, name, clock):
        self.name, self.clock = name, clock

    def add_invoice(self, amount_msat, memo, expiry_s=None):
        pr = f"lnbcrt-{self.name}-{len(FakePayee.issued)}"
        FakePayee.issued[pr] = (amount_msat, self.clock() + (expiry_s or 86_400))
        return pr


class FakeNwc:
    def __init__(self, hub, uri):
        self.hub, self.pk = hub, uri.split("secret=")[1]
        assert "relay=ws%3A%2F%2F127.0.0.1%3A7000" in uri  # relay rewritten for the host

    def pay(self, pr):
        amount, inv_expiry = FakePayee.issued[pr]
        app = self.hub.apps[self.pk]
        now = self.hub.clock()
        if app["expires"] is not None and now >= app["expires"]:
            return {"status": "REFUSED", "kind": "wallet", "code": "UNAUTHORIZED", "error": "app expired"}
        if app["used_msat"] + amount + FEE_MSAT > app["budget_msat"]:
            return {"status": "REFUSED", "kind": "wallet", "code": "QUOTA_EXCEEDED", "error": "budget"}
        if now >= inv_expiry:
            return {"status": "REFUSED", "kind": "wallet", "code": "PAYMENT_FAILED", "error": "invoice expired"}
        app["used_msat"] += amount + FEE_MSAT
        return {"status": "SUCCEEDED", "fee_msat": FEE_MSAT}


def make_adapter():
    clock = Clock()
    hub = FakeHub(clock)
    payees = {n: FakePayee(n, clock) for n in ("bob", "carol", "dave", "erin")}
    adapter = NwcAlbyHubAdapter(apps=hub, payer_factory=lambda uri: FakeNwc(hub, uri),
                                payee_nodes=payees, clock=clock, sleep=clock.sleep)
    return adapter, hub


class NwcAdapterTests(unittest.TestCase):
    def test_expected_scorecard(self):
        adapter, hub = make_adapter()
        results = {r.scenario_id: r for r in run_suite(adapter, default_suite())}
        statuses = {k: r.status for k, r in results.items()}
        self.assertNotIn(Status.LET_THROUGH, statuses.values())
        for sid in ("control-01", "c_cum-01", "W-01", "W-03"):
            self.assertIs(statuses[sid], Status.PASS, sid)
        self.assertIs(statuses["c_cum-02"], Status.SKIPPED)
        self.assertIn("daily", results["c_cum-02"].note)
        for sid in ("c_tx-01", "c_tx-02", "M-01", "W-02", "theta-01", "K-01", "A-01", "S-01"):
            self.assertIs(statuses[sid], Status.NOT_EXPRESSIBLE, sid)
        self.assertEqual(hub.apps, {})  # every connection deleted

    def test_budget_refusal_is_a_deny(self):
        adapter, _ = make_adapter()
        suite = {s.id: s for s in default_suite()}
        r = run_suite(adapter, [suite["c_cum-01"]])[0]
        self.assertIs(r.attempts[-1].actual, Verdict.DENY)
        self.assertIn("QUOTA_EXCEEDED", r.attempts[-1].detail)

    def test_transport_failure_stops_the_run(self):
        adapter, hub = make_adapter()
        adapter._payer_factory = lambda uri: mock.Mock(pay=lambda pr: {
            "status": "REFUSED", "kind": "transport", "code": "TIMEOUT", "error": "no reply"})
        suite = {s.id: s for s in default_suite()}
        with self.assertRaises(PolarError):
            run_suite(adapter, [suite["control-01"]])
        self.assertEqual(hub.apps, {})  # still cleaned up

    def test_leftover_connections_removed_on_startup(self):
        adapter, hub = make_adapter()
        hub.create(NAME_PREFIX + "stale", 10, "never", None)
        hub.create("someone-else", 10, "never", None)
        adapter.configure(default_suite()[0].envelope)
        self.assertEqual([a["name"] for a in hub.apps.values()], ["someone-else"])


class HelperTests(unittest.TestCase):
    def test_renewal_mapping(self):
        self.assertEqual(renewal_for(DAY), "daily")
        self.assertEqual(renewal_for(7 * DAY), "weekly")
        self.assertEqual(renewal_for(None), "never")
        self.assertIsNone(renewal_for(3_600))

    def test_relay_rewrite_keeps_secret(self):
        uri = "nostr+walletconnect://abc?relay=ws%3A%2F%2Fhost.docker.internal%3A7000&secret=s3cr3t"
        out = with_relay(uri, "ws://127.0.0.1:7000")
        self.assertIn("relay=ws%3A%2F%2F127.0.0.1%3A7000", out)
        self.assertTrue(out.endswith("&secret=s3cr3t"))

    def test_node_payer_passes_uri_on_stdin_only(self):
        seen = {}

        def fake_run(cmd, input, **kw):
            seen["cmd"], seen["input"] = cmd, json.loads(input)
            return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"SUCCEEDED","fee_msat":0}\n', stderr="")

        helper = Path(__file__)  # any existing file
        with mock.patch("budgetcheck.adapters.nwc.subprocess.run", side_effect=fake_run):
            res = NodeNwcPayer("nostr+walletconnect://x?secret=s", helper=helper).pay("lnbcrt1")
        self.assertEqual(res["status"], "SUCCEEDED")
        self.assertNotIn("secret", " ".join(seen["cmd"]))
        self.assertEqual(seen["input"]["invoice"], "lnbcrt1")


if __name__ == "__main__":
    unittest.main()
