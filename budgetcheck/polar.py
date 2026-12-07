"""Minimal LND REST client for a local Polar regtest network. Standard library only.

Node ports and credential paths come from Polar's own networks.json, so nothing
is copied by hand. TLS pins each node's own self-signed certificate; the
hostname check is off because that certificate names Docker-internal hosts.
Regtest only.
"""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional


class PolarError(RuntimeError):
    """Polar's files or a node could not be found or reached."""


def find_networks_json(explicit: Optional[str] = None) -> Path:
    candidates = [Path(explicit)] if explicit else [
        Path.home() / ".polar" / "networks" / "networks.json",
        Path(os.environ.get("APPDATA", "")) / "polar" / "networks" / "networks.json",
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise PolarError("Could not find Polar's networks.json. Set BUDGETCHECK_POLAR_JSON to its path.")


def load_network(networks_json: Path, network_name: str) -> dict:
    data = json.loads(networks_json.read_text(encoding="utf-8"))
    for net in data.get("networks", []):
        if net.get("name") == network_name:
            return net
    names = [n.get("name") for n in data.get("networks", [])]
    raise PolarError(f"No network named {network_name!r} in {networks_json}. Found: {names}")


def load_lnd_nodes(networks_json: Path, network_name: str) -> dict[str, dict]:
    """LND nodes only. Lightning Terminal (litd) nodes run LND inside too but are listed separately."""
    nodes = load_network(networks_json, network_name).get("nodes", {}).get("lightning", [])
    return {n["name"]: n for n in nodes if n.get("implementation") == "LND"}


def container_name(network: dict, node_name: str) -> str:
    return f"polar-n{network['id']}-{node_name}"


class LndRest:
    """REST client for one node. Pass macaroon_hex to act with a narrower credential
    (for example a Lightning Terminal account macaroon) instead of the admin macaroon."""

    def __init__(self, node: dict, macaroon_hex: Optional[str] = None):
        self.name = node["name"]
        self.base = f"https://127.0.0.1:{node['ports']['rest']}"
        self.macaroon = macaroon_hex or Path(node["paths"]["adminMacaroon"]).read_bytes().hex()
        ctx = ssl.create_default_context(cafile=node["paths"]["tlsCert"])
        ctx.check_hostname = False
        self.ctx = ctx

    def _open(self, method: str, path: str, body: Optional[dict] = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Grpc-Metadata-macaroon": self.macaroon})
        try:
            return urllib.request.urlopen(req, context=self.ctx, timeout=60)
        except urllib.error.URLError as e:
            if isinstance(e, urllib.error.HTTPError):
                raise
            raise PolarError(f"Could not reach {self.name} at {self.base}: {e.reason}. "
                             "Is the Polar network started?") from e

    def get(self, path: str) -> dict:
        with self._open("GET", path) as r:
            return json.load(r)

    def post(self, path: str, body: dict) -> dict:
        with self._open("POST", path, body) as r:
            return json.load(r)

    def add_invoice(self, amount_msat: int, memo: str, expiry_s: Optional[int] = None) -> str:
        body = {"value_msat": str(amount_msat), "memo": memo}
        if expiry_s is not None:
            body["expiry"] = str(expiry_s)
        return self.post("/v1/invoices", body)["payment_request"]

    def pay(self, payment_request: str, fee_limit_sat: int = 100, timeout_s: int = 30) -> dict:
        """Pay through Router v2, which streams one JSON object per line.

        Returns {"status": "SUCCEEDED" | "FAILED", ...}. A refusal LND reports as
        an RPC error (for example an expired invoice) comes back as
        {"status": "REFUSED", "error": message} rather than raising.
        """
        body = {"payment_request": payment_request, "timeout_seconds": timeout_s,
                "fee_limit_sat": str(fee_limit_sat)}
        try:
            r = self._open("POST", "/v2/router/send", body)
        except urllib.error.HTTPError as e:
            return {"status": "REFUSED", "error": _error_message(e.read())}
        last: dict = {}
        with r:
            for line in r:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                if "error" in msg:
                    return {"status": "REFUSED", "error": _error_message(msg)}
                last = msg.get("result", msg)
                if last.get("status") in ("SUCCEEDED", "FAILED"):
                    break
        return last


def _error_message(raw) -> str:
    try:
        obj = json.loads(raw) if isinstance(raw, (bytes, str)) else raw
    except ValueError:
        return raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
    err = obj.get("error", obj)
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(err)
