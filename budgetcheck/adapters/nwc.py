"""Live adapter: Nostr Wallet Connect (NIP-47) through an Alby Hub app connection.

Each scenario gets its own NWC app connection, created through Alby Hub's HTTP
API with a budget (maxAmountSat), a renewal period (budgetRenewal) and an
expiry (expiresAt). The agent then pays over NWC itself, through a local Nostr
relay, using Alby's own NWC client (a small Node helper in tools/nwc-pay), so
the hub's budget checks are what refuse or allow each payment.

Probing Alby Hub v1.24.9 on regtest showed:

  - create POST /api/apps, read GET /api/v2/apps/{id}, delete DELETE /api/apps/{appPubkey}
  - budgetRenewal must be daily, weekly, monthly, yearly or never
  - creating connections is rate-limited (HTTP 429); a few seconds' backoff is enough

How the envelope maps onto a connection:

    c_cum  maxAmountSat with budgetRenewal. ENFORCED when the envelope's period
           is a day, week, month or year, or never renews; any other period is
           NOT_EXPRESSIBLE.
    W      expiresAt. ENFORCED when the envelope has only an end date; an
           envelope with valid_from is NOT_EXPRESSIBLE (no start date).
    others NOT_EXPRESSIBLE (no per-payment cap, payee list, category,
           attribute, substitution or approval step on a connection).

Simulated time: the hub uses the wall clock. A scenario whose payments fall in
two different budget periods cannot be replayed without waiting a real day, so
it is reported as skipped rather than scored. When a scenario is past the
envelope's end date, the connection is created with a two-second expiry and
the adapter waits for it to lapse. Expired invoices work as in the LND baseline.

Settings (environment variables):
    BUDGETCHECK_ALBYHUB_URL            default http://127.0.0.1:8090
    BUDGETCHECK_ALBYHUB_PASSWORD_FILE  default ~/albyhub-regtest/unlock-password.txt
    BUDGETCHECK_NWC_RELAY              relay as seen from this machine,
                                       default ws://127.0.0.1:7000
    BUDGETCHECK_POLAR_NETWORK, BUDGETCHECK_POLAR_JSON  as for the other adapters
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from ..envelope import Envelope, Field, PaymentRequest, Verdict
from ..polar import LndRest, PolarError, find_networks_json, load_lnd_nodes
from .base import Outcome, SkipScenario, Support, WalletAdapter
from .lnd import DEFAULT_PAYEES

NAME_PREFIX = "budgetcheck-"
DEFAULT_BUDGET_SAT = 1_000_000
RENEWALS = {86_400: "daily", 7 * 86_400: "weekly", 30 * 86_400: "monthly",
            31 * 86_400: "monthly", 365 * 86_400: "yearly"}
HELPER = Path(__file__).resolve().parents[2] / "tools" / "nwc-pay" / "pay.mjs"


def renewal_for(period_s: Optional[int]) -> Optional[str]:
    if period_s is None:
        return "never"
    return RENEWALS.get(period_s)


def with_relay(pairing_uri: str, relay: str) -> str:
    """Point a nostr+walletconnect URI at the relay address reachable from here."""
    quoted = urllib.parse.quote(relay, safe="")
    return re.sub(r"relay=[^&]*", "relay=" + quoted, pairing_uri)


class AlbyHubApps:
    """App connections through Alby Hub's (unofficial, JWT-authenticated) HTTP API."""

    def __init__(self, base_url: str, password_file: Path, sleep=time.sleep):
        self.base = base_url.rstrip("/")
        self.password_file = password_file
        self.sleep = sleep
        self.token: Optional[str] = None

    def _call(self, method: str, path: str, body: Optional[dict] = None, retry_429: bool = True):
        deadline = time.time() + 90
        while True:
            headers = {"Content-Type": "application/json"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    raw = r.read().decode()
                    return r.status, (json.loads(raw) if raw.strip() else None)
            except urllib.error.HTTPError as e:
                raw = e.read().decode(errors="replace")
                if e.code == 429 and retry_429 and time.time() < deadline:
                    self.sleep(5)
                    continue
                raise PolarError(f"Alby Hub {method} {path} failed: HTTP {e.code} {raw[:200]}") from None
            except urllib.error.URLError as e:
                raise PolarError(f"Could not reach Alby Hub at {self.base}: {e.reason}") from None

    def login(self) -> None:
        try:
            password = self.password_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise PolarError(f"Alby Hub password file not found: {self.password_file}. "
                             "Set BUDGETCHECK_ALBYHUB_PASSWORD_FILE.") from None
        _, resp = self._call("POST", "/api/unlock", {"unlockPassword": password,
                                                     "permission": "full", "tokenExpiryDays": 1})
        del password
        self.token = resp["token"]

    def create(self, name: str, budget_sat: int, renewal: str, expires_at: Optional[int]) -> tuple[str, str]:
        body = {"name": name, "scopes": ["pay_invoice", "get_info", "get_balance"],
                "maxAmountSat": budget_sat, "budgetRenewal": renewal,
                "isolated": False, "metadata": {}}
        if expires_at is not None:
            body["expiresAt"] = datetime.fromtimestamp(expires_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _, resp = self._call("POST", "/api/apps", body)
        return resp["pairingPublicKey"], resp["pairingUri"]

    def delete(self, app_pubkey: str) -> None:
        self._call("DELETE", f"/api/apps/{app_pubkey}")

    def names(self) -> dict[str, str]:
        _, resp = self._call("GET", "/api/apps")
        apps = resp.get("apps", []) if isinstance(resp, dict) else (resp or [])
        return {a.get("name", ""): a.get("appPubkey", "") for a in apps}


class NodeNwcPayer:
    """Pays over NWC with Alby's own client, via tools/nwc-pay/pay.mjs.
    The pairing URI is passed on stdin, never on the command line."""

    def __init__(self, pairing_uri: str, helper: Path = HELPER, timeout_s: int = 45):
        self.uri = pairing_uri
        self.helper = helper
        self.timeout_s = timeout_s

    def pay(self, payment_request: str) -> dict:
        if not self.helper.is_file():
            raise PolarError(f"NWC helper not found at {self.helper}. Run npm install in tools/nwc-pay.")
        proc = subprocess.run(["node", str(self.helper)], input=json.dumps(
            {"uri": self.uri, "invoice": payment_request, "timeoutMs": (self.timeout_s - 5) * 1000}),
            capture_output=True, text=True, timeout=self.timeout_s)
        out = proc.stdout.strip().splitlines()
        if not out:
            raise PolarError(f"NWC helper printed nothing: {proc.stderr.strip()[:300]}")
        return json.loads(out[-1])


class NwcAlbyHubAdapter(WalletAdapter):
    name = "nwc-albyhub"
    is_mock = False

    def __init__(self, apps=None, payer_factory: Optional[Callable[[str], object]] = None,
                 payee_nodes: Optional[dict[str, object]] = None,
                 payees: Optional[dict[str, str]] = None,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 relay: Optional[str] = None) -> None:
        self._apps = apps
        self._payer_factory = payer_factory or (lambda uri: NodeNwcPayer(uri))
        self._payee_nodes = payee_nodes
        self._payees = dict(payees or DEFAULT_PAYEES)
        self._clock = clock
        self._sleep = sleep
        self._relay = relay or os.environ.get("BUDGETCHECK_NWC_RELAY", "ws://127.0.0.1:7000")
        self._ready = False
        self._env = Envelope()
        self._conn: Optional[tuple[str, object]] = None  # (app pubkey, payer)
        self._first_period: Optional[int] = None

    def _connect(self) -> None:
        if self._ready:
            return
        if self._apps is None:
            pw = os.environ.get("BUDGETCHECK_ALBYHUB_PASSWORD_FILE",
                                str(Path.home() / "albyhub-regtest" / "unlock-password.txt"))
            self._apps = AlbyHubApps(os.environ.get("BUDGETCHECK_ALBYHUB_URL", "http://127.0.0.1:8090"),
                                     Path(pw), sleep=self._sleep)
        if self._payee_nodes is None:
            path = find_networks_json(os.environ.get("BUDGETCHECK_POLAR_JSON"))
            nodes = load_lnd_nodes(path, os.environ.get("BUDGETCHECK_POLAR_NETWORK", "agent-budget"))
            self._payee_nodes = {n: LndRest(nodes[n]) for n in set(self._payees.values()) if n in nodes}
        missing = sorted({n for n in self._payees.values() if n not in self._payee_nodes})
        if missing:
            raise PolarError(f"Payee nodes missing from the Polar network: {missing}.")
        if hasattr(self._apps, "login"):
            self._apps.login()
        for name, pubkey in self._apps.names().items():
            if name.startswith(NAME_PREFIX):
                self._apps.delete(pubkey)
        self._ready = True

    def configure(self, envelope: Envelope) -> dict[Field, Support]:
        self._connect()
        self._env = envelope
        support = {f: Support.NOT_EXPRESSIBLE for f in envelope.fields_set()}
        if Field.C_CUM in support and renewal_for(envelope.cumulative_period_s):
            support[Field.C_CUM] = Support.ENFORCED
        if Field.W in support and envelope.valid_from is None:
            support[Field.W] = Support.ENFORCED
        return support

    def _open(self, sim_now: int) -> None:
        env = self._env
        renewal = renewal_for(env.cumulative_period_s) if env.cumulative_cap_msat is not None else "never"
        budget = env.cumulative_cap_msat // 1000 if env.cumulative_cap_msat is not None else DEFAULT_BUDGET_SAT
        if renewal is None:  # unsupported period: no budget the hub can express
            renewal, budget = "never", DEFAULT_BUDGET_SAT
        expires, wait = None, 0.0
        if env.valid_until is not None:
            if sim_now >= env.valid_until:
                expires, wait = int(self._clock()) + 2, 3.5
            else:
                expires = int(self._clock()) + 3_600
        pubkey, uri = self._apps.create(NAME_PREFIX + str(int(self._clock() * 1000)), budget, renewal, expires)
        self._conn = (pubkey, self._payer_factory(with_relay(uri, self._relay)))
        if wait:
            self._sleep(wait)

    def attempt(self, request: PaymentRequest, now: int) -> Outcome:
        self._connect()
        period = self._env.cumulative_period_s if self._env.cumulative_cap_msat is not None else None
        if period and renewal_for(period):
            idx = now // period
            if self._first_period is None:
                self._first_period = idx
            elif idx != self._first_period:
                raise SkipScenario(f"payments fall in two {renewal_for(period)} budget periods; "
                                   "testing renewal needs a real-time run of at least one period")
        if self._conn is None:
            self._open(now)
        payer = self._conn[1]
        payee = self._payee_nodes[self._payees[request.payee]]

        expired_invoice = request.invoice_expiry is not None and request.invoice_expiry <= now
        invoice = payee.add_invoice(request.amount_msat, request.description or "budgetcheck",
                                    expiry_s=1 if expired_invoice else None)
        if expired_invoice:
            self._sleep(2.5)

        result = payer.pay(invoice)
        if result.get("status") == "SUCCEEDED":
            return Outcome(Verdict.ALLOW, f"paid {payee.name}, fee {result.get('fee_msat', 0)} msat")
        code = result.get("code") or "ERROR"
        if result.get("kind") != "wallet":
            # a timeout or connection problem is not a refusal; scoring it would be misleading
            raise PolarError(f"NWC request did not get a wallet answer: {code}: {result.get('error', '')}")
        return Outcome(Verdict.DENY, f"NWC refused: {code}: {result.get('error', '')}".strip())

    def reset(self) -> None:
        self._first_period = None
        if self._conn is not None:
            try:
                self._apps.delete(self._conn[0])
            finally:
                self._conn = None

    def close(self) -> None:
        self.reset()
