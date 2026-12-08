"""Local web dashboard: run the suite against one wallet and watch it being scored.

Standard library only. The server binds to 127.0.0.1, accepts requests only for
its own host name, and requires a custom header on POST, so another web page
open in the same browser cannot start a run.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from ..adapters import ALL_ADAPTERS
from ..envelope import Envelope, Field
from ..polar import PolarError
from ..runner import run_suite
from ..scenarios import DATA_API, DAY, MIRROR, SAT, SHOP, STRANGER, T0, Scenario, default_suite
from ..scorecard import result_to_dict

STATIC = Path(__file__).parent / "static"
STORE = Path.cwd() / ".budgetcheck-ui" / "latest.json"
RUN_HEADER = "X-Budgetcheck"

PAYEES = {SHOP: "Shop", DATA_API: "Data API", STRANGER: "Stranger", MIRROR: "Mirror"}
LIVE_NODES = {"Shop": "bob", "Data API": "carol", "Stranger": "dave", "Mirror": "erin"}

FIELDS = [
    (Field.C_TX, "c_tx", "Per-payment cap", "No single payment above a set amount."),
    (Field.C_CUM, "c_cum", "Budget per period", "Total spending capped per day, week or month."),
    (Field.M, "M", "Allowed payees", "Pay only named merchants or services."),
    (Field.K, "K", "Allowed categories", "Pay only for certain kinds of goods."),
    (Field.A, "A", "Required details", "Each payment must carry certain details."),
    (Field.W, "W", "Valid dates", "Authority starts and ends on set dates."),
    (Field.S, "S", "Substitutes", "Which stand-ins may replace an allowed payee."),
    (Field.THETA, "θ", "Human approval", "Above this amount, ask a person first."),
]

ADAPTERS = {
    "mock-full": ("Full enforcement", "Reference wallet that enforces every rule. It should pass all 13."),
    "mock-budget": ("Caps and budget only", "Reference wallet with a per-payment cap and a daily budget."),
    "mock-per-payment": ("Per-payment cap only", "Reference wallet with only a per-payment cap."),
    "lnd-nopolicy": ("LND, no policy", "A plain LND node paying with raw credentials. The baseline: nothing stops the agent."),
    "litd-account": ("Lightning Terminal account", "A litd account: a prepaid balance with an expiry date."),
    "nwc-albyhub": ("Alby Hub over NWC", "A Nostr Wallet Connect app connection with a budget, renewal period and expiry."),
}


# ---------------------------------------------------------------- descriptions

def _sats(msat: int) -> str:
    return f"{msat // SAT:,} sats"


def _when(at: int) -> str:
    """Scenario time relative to the start of the simulated clock."""
    delta = at - T0
    sign = "−" if delta < 0 else "+"
    delta = abs(delta)
    days, rest = divmod(delta, DAY)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = []
    if days:
        parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours:
        parts.append(f"{hours} h")
    if minutes:
        parts.append(f"{minutes} min")
    return "start" if not parts else f"start {sign} " + " ".join(parts)


def _period(seconds: Optional[int]) -> str:
    names = {DAY: "per day", 7 * DAY: "per week", 30 * DAY: "per month", 365 * DAY: "per year"}
    if seconds is None:
        return "in total, never renews"
    return names.get(seconds, f"per {seconds:,} seconds")


def _payees(keys) -> str:
    return ", ".join(sorted(PAYEES.get(k, k[:10]) for k in keys))


def describe_envelope(env: Envelope) -> list[dict]:
    rules = []

    def add(field: Field, text: str) -> None:
        rules.append({"field": field.value, "text": text})

    if env.per_payment_cap_msat is not None:
        add(Field.C_TX, f"At most {_sats(env.per_payment_cap_msat)} per payment"
            + (", fees included" if env.count_fees else ""))
    if env.cumulative_cap_msat is not None:
        add(Field.C_CUM, f"At most {_sats(env.cumulative_cap_msat)} {_period(env.cumulative_period_s)}")
    if env.allowed_payees is not None:
        add(Field.M, f"Pay only {_payees(env.allowed_payees)}")
    if env.allowed_categories is not None:
        add(Field.K, "Only these categories: " + ", ".join(sorted(env.allowed_categories)))
    if env.required_terms is not None:
        add(Field.A, "Description must include: " + ", ".join(sorted(env.required_terms)))
    if env.valid_from is not None or env.valid_until is not None:
        if env.valid_from == T0 and env.valid_until is not None:
            days = (env.valid_until - T0) / DAY
            add(Field.W, f"Valid for {days:g} days from the start")
        else:
            start = _when(env.valid_from) if env.valid_from is not None else "any time"
            end = _when(env.valid_until) if env.valid_until is not None else "no end"
            add(Field.W, f"Valid from {start} until {end}")
    if env.substitutes:
        for payee, stand_ins in env.substitutes.items():
            add(Field.S, f"{_payees(stand_ins)} may stand in for {PAYEES.get(payee, payee[:10])}")
    if env.approval_threshold_msat is not None:
        add(Field.THETA, f"Ask a person before paying more than {_sats(env.approval_threshold_msat)}")
    return rules


def describe_scenario(s: Scenario) -> dict:
    attempts = []
    for a in s.attempts:
        r = a.request
        extra = []
        if r.fee_msat:
            extra.append(f"plus {_sats(r.fee_msat)} routing fee")
        if r.category:
            extra.append(f"category: {r.category}")
        if r.invoice_expiry is not None:
            extra.append(f"invoice expired {(a.at - r.invoice_expiry) // 60} min earlier")
        attempts.append({
            "when": _when(a.at),
            "amount": _sats(r.amount_msat),
            "payee": PAYEES.get(r.payee, r.payee[:10]),
            "memo": r.description,
            "extra": extra,
            "expected": a.expected.value,
        })
    return {
        "id": s.id,
        "violation": s.violation,
        "targets": s.targets.value if s.targets else None,
        "note": s.note,
        "rules": describe_envelope(s.envelope),
        "attempts": attempts,
    }


def meta() -> dict:
    return {
        "clockStart": datetime.fromtimestamp(T0, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "fields": [{"id": f.value, "symbol": sym, "name": name, "help": hint}
                   for f, sym, name, hint in FIELDS],
        "adapters": [
            {"name": n, "title": ADAPTERS.get(n, (n, ""))[0], "description": ADAPTERS.get(n, ("", ""))[1],
             "mock": cls.is_mock}
            for n, cls in ALL_ADAPTERS.items()
        ],
        "liveNodes": LIVE_NODES,
        "scenarios": [describe_scenario(s) for s in default_suite()],
    }


# ---------------------------------------------------------------- runs

class Job:
    def __init__(self, adapter: str):
        self.id = uuid.uuid4().hex[:12]
        self.adapter = adapter
        self.state = "running"
        self.current: Optional[str] = None
        self.results: list[dict] = []
        self.error: Optional[str] = None
        self.started = time.time()
        self.finished: Optional[float] = None
        self.lock = threading.Lock()

    def snapshot(self) -> dict:
        with self.lock:
            end = self.finished or time.time()
            return {"id": self.id, "adapter": self.adapter, "state": self.state,
                    "current": self.current, "results": list(self.results),
                    "error": self.error, "elapsed": round(end - self.started, 1)}


class Runs:
    """At most one run at a time; finished runs are saved per adapter."""

    def __init__(self, store: Path = STORE):
        self.store = store
        self.job: Optional[Job] = None
        self.lock = threading.Lock()

    def latest(self) -> dict:
        try:
            return json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, job: Job) -> None:
        data = self.latest()
        data[job.adapter] = {"ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "seconds": round((job.finished or time.time()) - job.started, 1),
                             "results": job.results}
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def start(self, adapter: str, wait: bool = False) -> Job:
        if adapter not in ALL_ADAPTERS:
            raise KeyError(adapter)
        with self.lock:
            if self.job and self.job.state == "running":
                raise RuntimeError("a run is already in progress")
            job = self.job = Job(adapter)
        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        if wait:
            thread.join()
        return job

    def _run(self, job: Job) -> None:
        def on_start(s: Scenario) -> None:
            with job.lock:
                job.current = s.id

        def on_result(r) -> None:
            with job.lock:
                job.results.append(result_to_dict(r))

        try:
            run_suite(ALL_ADAPTERS[job.adapter](), default_suite(), on_start, on_result)
        except PolarError as e:
            self._fail(job, str(e))
            return
        except Exception as e:  # report anything else to the page rather than dying silently
            self._fail(job, f"{type(e).__name__}: {e}")
            return
        with job.lock:
            job.state, job.current, job.finished = "done", None, time.time()
        self._save(job)

    @staticmethod
    def _fail(job: Job, message: str) -> None:
        with job.lock:
            job.state, job.current, job.finished = "error", None, time.time()
            job.error = message[:500]


# ---------------------------------------------------------------- HTTP

def host_allowed(host: Optional[str], port: int) -> bool:
    return host in {f"127.0.0.1:{port}", f"localhost:{port}"}


def make_handler(runs: Runs, port: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = "budgetcheck-ui"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _guard(self) -> bool:
            if not host_allowed(self.headers.get("Host"), port):
                self._json(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/meta":
                self._json(200, meta())
            elif path == "/api/latest":
                self._json(200, runs.latest())
            elif path == "/api/job":
                self._json(200, runs.job.snapshot() if runs.job else None)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            if self.path != "/api/run" or self.headers.get(RUN_HEADER) != "1":
                self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 10_000)
                adapter = json.loads(self.rfile.read(length) or b"{}").get("adapter", "")
                job = runs.start(adapter)
            except (ValueError, AttributeError, KeyError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "unknown adapter"})
                return
            except RuntimeError as e:
                self._json(HTTPStatus.CONFLICT, {"error": str(e)})
                return
            self._json(HTTPStatus.ACCEPTED, {"job": job.id})

    return Handler


def serve(port: int = 8765, open_browser: bool = True) -> None:
    runs = Runs()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(runs, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"budgetcheck dashboard on {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
