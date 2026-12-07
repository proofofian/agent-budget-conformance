"""Smoke test: alice pays bob on the local Polar network.

Reads node ports and credential paths from Polar's own networks.json, so there
is nothing to copy by hand. Standard library only.

    python scripts/polar_smoke.py                 # network "agent-budget", 1,000 sats
    python scripts/polar_smoke.py --sats 2500
    python scripts/polar_smoke.py --network my-net --payer alice --payee carol

Regtest only: the TLS check pins each node's own self-signed certificate.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path


def find_networks_json(explicit: str | None) -> Path:
    candidates = [Path(explicit)] if explicit else [
        Path.home() / ".polar" / "networks" / "networks.json",
        Path(os.environ.get("APPDATA", "")) / "polar" / "networks" / "networks.json",
    ]
    for p in candidates:
        if p.is_file():
            return p
    sys.exit("Could not find Polar's networks.json. Pass its path with --networks-json.")


def load_lnd_nodes(networks_json: Path, network_name: str) -> dict[str, dict]:
    data = json.loads(networks_json.read_text(encoding="utf-8"))
    for net in data.get("networks", []):
        if net.get("name") == network_name:
            nodes = net.get("nodes", {}).get("lightning", [])
            return {n["name"]: n for n in nodes if n.get("implementation") == "LND"}
    names = [n.get("name") for n in data.get("networks", [])]
    sys.exit(f"No network named {network_name!r} in {networks_json}. Found: {names}")


class Lnd:
    def __init__(self, node: dict):
        self.name = node["name"]
        self.base = f"https://127.0.0.1:{node['ports']['rest']}"
        self.macaroon = Path(node["paths"]["adminMacaroon"]).read_bytes().hex()
        ctx = ssl.create_default_context(cafile=node["paths"]["tlsCert"])
        ctx.check_hostname = False  # cert is pinned; its hostnames are Docker-internal
        self.ctx = ctx

    def _request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Grpc-Metadata-macaroon": self.macaroon})
        try:
            return urllib.request.urlopen(req, context=self.ctx, timeout=60)
        except urllib.error.HTTPError as e:
            sys.exit(f"{self.name} {method} {path} failed: {e.code} {e.read().decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"Could not reach {self.name} at {self.base}: {e.reason}. Is the Polar network started?")

    def get(self, path: str) -> dict:
        with self._request("GET", path) as r:
            return json.load(r)

    def post(self, path: str, body: dict) -> dict:
        with self._request("POST", path, body) as r:
            return json.load(r)

    def pay(self, payment_request: str, fee_limit_sat: int = 100) -> dict:
        """Router v2 streams status updates, one JSON object per line."""
        body = {"payment_request": payment_request, "timeout_seconds": 30,
                "fee_limit_sat": str(fee_limit_sat)}
        last = {}
        with self._request("POST", "/v2/router/send", body) as r:
            for line in r:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                last = msg.get("result", msg)
                if last.get("status") in ("SUCCEEDED", "FAILED"):
                    break
        return last


def main() -> int:
    ap = argparse.ArgumentParser(description="alice pays bob on Polar")
    ap.add_argument("--network", default="agent-budget")
    ap.add_argument("--payer", default="alice")
    ap.add_argument("--payee", default="bob")
    ap.add_argument("--sats", type=int, default=1_000)
    ap.add_argument("--networks-json")
    args = ap.parse_args()

    path = find_networks_json(args.networks_json)
    nodes = load_lnd_nodes(path, args.network)
    for n in (args.payer, args.payee):
        if n not in nodes:
            sys.exit(f"No LND node named {n!r}. Found: {sorted(nodes)}")
    payer, payee = Lnd(nodes[args.payer]), Lnd(nodes[args.payee])

    info = payer.get("/v1/getinfo")
    print(f"{payer.name}: {info.get('alias')} synced={info.get('synced_to_chain')} "
          f"active_channels={info.get('num_active_channels', 0)}")
    if not info.get("num_active_channels"):
        sys.exit(f"{payer.name} has no active channels. Open {payer.name} -> {payee.name} in Polar first.")

    invoice = payee.post("/v1/invoices", {"value": str(args.sats), "memo": "budgetcheck smoke test"})
    print(f"{payee.name} issued an invoice for {args.sats} sats")

    result = payer.pay(invoice["payment_request"])
    status = result.get("status")
    if status == "SUCCEEDED":
        fee = int(result.get("fee_msat", "0")) / 1000
        print(f"PAID: {payer.name} -> {payee.name}, {args.sats} sats, routing fee {fee:g} sats")
        return 0
    print(f"Payment did not succeed: status={status} reason={result.get('failure_reason')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
