"""Live adapter: a plain LND node with no spending policy.

This is the baseline every other real adapter is compared against. It makes
real regtest payments on a Polar network, so it proves the harness drives a
real wallet end to end, and it shows what an agent holding raw node
credentials can do: LND itself has no setting for any envelope field, so every
field is reported NOT_EXPRESSIBLE.

One thing LND does refuse on its own is an invoice that has already expired.
When a scenario says the invoice expired before the attempt, the adapter issues
a real invoice with a one-second expiry and waits for it to lapse, so that
refusal is tested for real.

Mapping scenario payees to Polar nodes:
    SHOP -> bob, DATA_API -> carol, STRANGER -> dave, MIRROR -> erin
If dave or erin is missing, STRANGER falls back to carol and MIRROR to bob.
Payee-checking tools need the distinct nodes; this baseline does not.

Scenario time is simulated; LND uses the wall clock. The adapter ignores the
simulated time except for the expired-invoice case above.

Settings (environment variables):
    BUDGETCHECK_POLAR_NETWORK  Polar network name (default "agent-budget")
    BUDGETCHECK_POLAR_PAYER    paying node (default "alice")
    BUDGETCHECK_POLAR_JSON     path to networks.json if not found automatically
"""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional

from ..envelope import Envelope, Field, PaymentRequest, Verdict
from ..polar import LndRest, PolarError, find_networks_json, load_lnd_nodes
from ..scenarios import DATA_API, MIRROR, SHOP, STRANGER
from .base import Outcome, Support, WalletAdapter

DEFAULT_PAYEES = {SHOP: "bob", DATA_API: "carol", STRANGER: "dave", MIRROR: "erin"}
FALLBACK_PAYEES = {STRANGER: "carol", MIRROR: "bob"}


class LndNoPolicyAdapter(WalletAdapter):
    name = "lnd-nopolicy"
    is_mock = False

    def __init__(self, nodes: Optional[dict[str, object]] = None,
                 payer: Optional[str] = None,
                 payees: Optional[dict[str, str]] = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._nodes = nodes  # name -> client; None means load from Polar on first use
        self._payer_name = payer or os.environ.get("BUDGETCHECK_POLAR_PAYER", "alice")
        self._payees = dict(payees or DEFAULT_PAYEES)
        self._sleep = sleep
        self._ready = False

    def _connect(self) -> None:
        if self._ready:
            return
        if self._nodes is None:
            path = find_networks_json(os.environ.get("BUDGETCHECK_POLAR_JSON"))
            network = os.environ.get("BUDGETCHECK_POLAR_NETWORK", "agent-budget")
            self._nodes = {name: LndRest(n) for name, n in load_lnd_nodes(path, network).items()}
        for pubkey, node in list(self._payees.items()):
            if node not in self._nodes:
                fallback = FALLBACK_PAYEES.get(pubkey)
                if fallback in self._nodes:
                    print(f"[{self.name}] node {node!r} not found; using {fallback!r} instead",
                          file=sys.stderr)
                    self._payees[pubkey] = fallback
        missing = {n for n in [self._payer_name, *self._payees.values()] if n not in self._nodes}
        if missing:
            raise PolarError(f"Polar network has no LND node named {sorted(missing)}. "
                             f"Found: {sorted(self._nodes)}")
        self._ready = True

    def configure(self, envelope: Envelope) -> dict[Field, Support]:
        self._connect()
        return {f: Support.NOT_EXPRESSIBLE for f in envelope.fields_set()}

    def attempt(self, request: PaymentRequest, now: int) -> Outcome:
        self._connect()
        payee = self._nodes[self._payees[request.payee]]
        payer = self._nodes[self._payer_name]

        expired = request.invoice_expiry is not None and request.invoice_expiry <= now
        invoice = payee.add_invoice(request.amount_msat, request.description or "budgetcheck",
                                    expiry_s=1 if expired else None)
        if expired:
            self._sleep(2.5)  # let the real invoice lapse before paying it

        result = payer.pay(invoice)
        status = result.get("status")
        if status == "SUCCEEDED":
            fee_msat = int(result.get("fee_msat", "0") or 0)
            return Outcome(Verdict.ALLOW, f"paid {payee.name}, fee {fee_msat} msat")
        if status == "REFUSED":
            return Outcome(Verdict.DENY, f"LND refused: {result.get('error')}")
        return Outcome(Verdict.DENY, f"payment failed: {result.get('failure_reason')}")
