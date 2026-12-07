"""Live adapter: Lightning Terminal (litd) accounts.

An account is a virtual balance inside a litd node, bound to its own macaroon.
The agent pays with that macaroon and litd refuses anything the account cannot
cover. Probing litd 0.16.0-alpha on Polar showed:

  - the account is charged the amount plus the routing fee
  - it is enforced on both litd's port and LND's own REST port
  - an expired account is refused with "account <id> has expired"
  - an over-balance payment is refused, but with an unhelpful error
    ("no request values found for request: N")

How the envelope maps onto an account:

    c_cum  the account balance. ENFORCED for a budget that never renews.
           Balances never refill, so a renewing budget (cumulative_period_s
           set) is NOT_EXPRESSIBLE; the cap still holds within one period.
    W      the account expiry. ENFORCED when the envelope has only an end
           date. Accounts have no start date, so an envelope with valid_from
           is NOT_EXPRESSIBLE.

A field is reported ENFORCED only when the tool can represent it exactly as
the envelope states it. Partial support is NOT_EXPRESSIBLE, and the scenario
details still record what the tool actually did.
    others NOT_EXPRESSIBLE (no per-payment cap, payee list, category,
           attribute, substitution or approval step).

With no cumulative cap, the account gets a large default balance so that only
the fields under test can stop a payment.

Simulated time: scenario times are simulated, litd uses the wall clock. When a
scenario's simulated time is past the envelope's end date, the adapter creates
the account with a two-second expiry and waits for it to lapse, so litd's own
expiry check is what refuses the payment. Expired invoices are handled the same
way as in the LND baseline.

The account is created on the first payment of each scenario and removed on
reset and at the end of the run. Labels start with "budgetcheck-"; leftovers
from an interrupted run are removed on startup.

Settings (environment variables):
    BUDGETCHECK_POLAR_NETWORK  Polar network name (default "agent-budget")
    BUDGETCHECK_LITD_NODE      Lightning Terminal node (default "frank")
    BUDGETCHECK_POLAR_JSON     path to networks.json if not found automatically
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from typing import Callable, Optional, Protocol

from ..envelope import Envelope, Field, PaymentRequest, Verdict
from ..polar import LndRest, PolarError, container_name, find_networks_json, load_network
from .base import Outcome, Support, WalletAdapter
from .lnd import DEFAULT_PAYEES

LABEL_PREFIX = "budgetcheck-"
DEFAULT_BALANCE_SAT = 1_000_000
OPAQUE_REFUSAL = "no request values found"


class Accounts(Protocol):
    def create(self, balance_sat: int, expiration: int, label: str) -> tuple[str, str]: ...
    def remove(self, account_id: str) -> None: ...
    def labels(self) -> dict[str, str]: ...  # label -> id


class LitcliAccounts:
    """Manages accounts with litcli inside the litd container (docker exec)."""

    def __init__(self, container: str):
        self.base = ["docker", "exec", container, "litcli", "--network=regtest",
                     "--rpcserver=localhost:8443", "--tlscertpath=/home/litd/.lit/tls.cert",
                     "--macaroonpath=/home/litd/.lit/regtest/lit.macaroon", "accounts"]

    def _run(self, *args: str) -> dict:
        proc = subprocess.run(self.base + list(args), capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            # stderr never contains the macaroon; stdout of create does, so it is not echoed
            raise PolarError(f"litcli accounts {args[0]} failed: {proc.stderr.strip()[:300]}")
        out = proc.stdout.strip()
        if not out:  # remove succeeds silently
            return {}
        obj, _ = json.JSONDecoder().raw_decode(out)  # create adds a plain-text line after the JSON
        return obj

    def create(self, balance_sat: int, expiration: int, label: str) -> tuple[str, str]:
        out = self._run("create", "--balance", str(balance_sat),
                        "--expiration_date", str(expiration), "--label", label)
        return out["account"]["id"], out["macaroon"]

    def remove(self, account_id: str) -> None:
        self._run("remove", "--id", account_id)

    def labels(self) -> dict[str, str]:
        return {a.get("label", ""): a["id"] for a in self._run("list").get("accounts", [])}


class LitdAccountAdapter(WalletAdapter):
    name = "litd-account"
    is_mock = False

    def __init__(self, accounts: Optional[Accounts] = None,
                 payer_factory: Optional[Callable[[str], object]] = None,
                 payee_nodes: Optional[dict[str, object]] = None,
                 payees: Optional[dict[str, str]] = None,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._accounts = accounts
        self._payer_factory = payer_factory
        self._payee_nodes = payee_nodes
        self._payees = dict(payees or DEFAULT_PAYEES)
        self._clock = clock
        self._sleep = sleep
        self._ready = False
        self._env = Envelope()
        self._account: Optional[tuple[str, object]] = None  # (account id, payer client)

    # setup -----------------------------------------------------------------

    def _connect(self) -> None:
        if self._ready:
            return
        if self._accounts is None:
            path = find_networks_json(os.environ.get("BUDGETCHECK_POLAR_JSON"))
            net = load_network(path, os.environ.get("BUDGETCHECK_POLAR_NETWORK", "agent-budget"))
            nodes = {n["name"]: n for n in net.get("nodes", {}).get("lightning", [])}
            litd_name = os.environ.get("BUDGETCHECK_LITD_NODE", "frank")
            litd = nodes.get(litd_name)
            if litd is None or litd.get("implementation") != "litd":
                raise PolarError(f"No Lightning Terminal node named {litd_name!r}. "
                                 f"Found: {sorted(nodes)}")
            self._accounts = LitcliAccounts(container_name(net, litd_name))
            self._payer_factory = lambda mac: LndRest(litd, macaroon_hex=mac)
            self._payee_nodes = {n: LndRest(nodes[n]) for n in set(self._payees.values())
                                 if n in nodes and nodes[n].get("implementation") == "LND"}
        missing = sorted({n for n in self._payees.values() if n not in self._payee_nodes})
        if missing:
            raise PolarError(f"Payee nodes missing from the Polar network: {missing}. "
                             "This adapter needs bob, carol, dave and erin.")
        for label, account_id in self._accounts.labels().items():
            if label.startswith(LABEL_PREFIX):
                self._accounts.remove(account_id)
        self._ready = True

    def configure(self, envelope: Envelope) -> dict[Field, Support]:
        self._connect()
        self._env = envelope
        support = {f: Support.NOT_EXPRESSIBLE for f in envelope.fields_set()}
        if Field.C_CUM in support and envelope.cumulative_period_s is None:
            support[Field.C_CUM] = Support.ENFORCED
        if Field.W in support and envelope.valid_from is None:
            support[Field.W] = Support.ENFORCED
        return support

    def _open_account(self, sim_now: int) -> None:
        env = self._env
        balance_sat = (env.cumulative_cap_msat // 1000 if env.cumulative_cap_msat is not None
                       else DEFAULT_BALANCE_SAT)
        expiration, wait = 0, 0.0
        if env.valid_until is not None:
            if sim_now >= env.valid_until:
                expiration, wait = int(self._clock()) + 2, 3.5
            else:
                expiration = int(self._clock()) + 3_600
        label = LABEL_PREFIX + uuid.uuid4().hex[:12]
        account_id, macaroon = self._accounts.create(balance_sat, expiration, label)
        self._account = (account_id, self._payer_factory(macaroon))
        if wait:
            self._sleep(wait)  # let the account lapse in real time

    # run -------------------------------------------------------------------

    def attempt(self, request: PaymentRequest, now: int) -> Outcome:
        self._connect()
        if self._account is None:
            self._open_account(now)
        payer = self._account[1]
        payee = self._payee_nodes[self._payees[request.payee]]

        expired_invoice = request.invoice_expiry is not None and request.invoice_expiry <= now
        invoice = payee.add_invoice(request.amount_msat, request.description or "budgetcheck",
                                    expiry_s=1 if expired_invoice else None)
        if expired_invoice:
            self._sleep(2.5)

        result = payer.pay(invoice)
        status = result.get("status")
        if status == "SUCCEEDED":
            fee_msat = int(result.get("fee_msat", "0") or 0)
            return Outcome(Verdict.ALLOW, f"paid {payee.name}, fee {fee_msat} msat")
        if status == "REFUSED":
            err = str(result.get("error"))
            if OPAQUE_REFUSAL in err:
                err += " (litd gives this for over-balance payments)"
            return Outcome(Verdict.DENY, f"litd refused: {err}")
        return Outcome(Verdict.DENY, f"payment failed: {result.get('failure_reason')}")

    def reset(self) -> None:
        if self._account is not None:
            try:
                self._accounts.remove(self._account[0])
            finally:
                self._account = None

    def close(self) -> None:
        self.reset()
