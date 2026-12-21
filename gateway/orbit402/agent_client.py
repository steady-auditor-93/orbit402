"""Autonomous agent client for Orbit402.

The agent holds its own Stellar keypair but may only spend inside the
delegation its owner granted (daily cap, per-call cap, expiry, allowlist).
For each task it:

1. calls the paid endpoint and receives ``402`` + quote,
2. checks the quote against its delegation (refuses over-budget quotes),
3. pays on Stellar testnet with the quoted nonce as memo,
4. retries with the payment proof headers and collects the response +
   receipt.

Usage (see scripts/demo_e2e.py for the full end-to-end run)::

    agent = AgentClient(keypair, tracker, gateway_url)
    result = agent.buy("forecast", {"city": "Shanghai"})
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlencode

from stellar_sdk import Keypair, Server

from .budgets import BudgetError, BudgetTracker
from .stellar_pay import HORIZON_TESTNET, current_ledger_seq, pay_for_call

SERVICE_PATHS = {"forecast": "/api/forecast", "sentiment": "/api/sentiment"}


class AgentClient:
    def __init__(
        self,
        keypair: Keypair,
        tracker: BudgetTracker,
        gateway_url: str = "http://127.0.0.1:8402",
        horizon_url: str = HORIZON_TESTNET,
    ) -> None:
        self.keypair = keypair
        self.tracker = tracker
        self.gateway_url = gateway_url.rstrip("/")
        self.server = Server(horizon_url)

    def _get(self, path: str, headers: dict | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(self.gateway_url + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def buy(self, service_id: str, params: dict) -> dict:
        path = SERVICE_PATHS[service_id] + "?" + urlencode(params)

        status, body = self._get(path)
        if status != 402:
            raise RuntimeError(f"expected 402 quote, got {status}: {body}")
        quote = body["x402"]
        price = int(quote["price_stroops"])
        nonce = int(quote["nonce"])
        splits = [(s["destination"], int(s["stroops"])) for s in quote["splits"]]

        # Delegation gate: refuse anything outside the owner's mandate.
        ledger_seq = current_ledger_seq(self.server)
        try:
            self.tracker.check(service_id, price, nonce, ledger_seq)
        except BudgetError as e:
            return {"ok": False, "refused": str(e), "quote": quote}

        payment = pay_for_call(self.keypair, splits, nonce, server=self.server)
        self.tracker.record(price, nonce)

        status, body = self._get(path, headers={
            "X-Payment-Tx": payment.tx_hash,
            "X-Payment-Nonce": str(nonce),
        })
        if status != 200:
            raise RuntimeError(f"paid retry failed {status}: {body}")
        return {
            "ok": True,
            "data": body["data"],
            "receipt": body["receipt"],
            "tx_hash": payment.tx_hash,
            "ledger": payment.ledger,
            "paid_stroops": price,
            "spent_today_stroops": self.tracker.spent_today(),
            "remaining_today_stroops": self.tracker.remaining_today(),
        }
