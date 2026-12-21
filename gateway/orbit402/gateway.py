"""Orbit402 HTTP gateway: the x402 handshake for Stellar.

Flow
----
1. Agent requests a paid endpoint without payment.
2. Gateway replies ``402 Payment Required`` with a JSON payment quote:
   service id, price (stroops + XLM), pay-to splits, a fresh nonce, the
   memo to use, and the Stellar network.
3. Agent pays on Stellar testnet (classic payment with memo
   ``o402:<nonce>``, or the Soroban contract's ``pay()``).
4. Agent retries with headers ``X-Payment-Tx: <hash>`` and
   ``X-Payment-Nonce: <nonce>``.
5. Gateway verifies the transaction on Horizon, checks the nonce was
   issued by this gateway and is unused, then serves the paid response
   together with a receipt (tx hash, ledger, amount).

Demo paid endpoints (stand-ins for real AI/data APIs):

* ``GET /api/forecast?city=...``  -- weather-style forecast JSON
* ``GET /api/sentiment?text=...`` -- lexicon sentiment score
* ``GET /api/quote``              -- price list (free)

Run: ``python -m orbit402.gateway --provider G... [--platform G...]``
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .budgets import split_amounts, stroops_to_xlm
from .stellar_pay import memo_for_nonce, verify_payment

SERVICES: dict[str, dict] = {
    "forecast": {"price_stroops": 500_000, "path": "/api/forecast"},   # 0.05 XLM
    "sentiment": {"price_stroops": 300_000, "path": "/api/sentiment"},  # 0.03 XLM
}
PATH_TO_SERVICE = {v["path"]: k for k, v in SERVICES.items()}

POSITIVE = {"great", "good", "love", "bullish", "moon", "win", "best", "happy"}
NEGATIVE = {"bad", "hate", "bearish", "crash", "lose", "worst", "sad", "scam"}


class GatewayState:
    def __init__(self, provider: str, platform: str | None = None) -> None:
        self.provider = provider
        self.platform = platform
        self._lock = threading.Lock()
        self._issued_nonces: set[int] = set()
        self._used_nonces: set[int] = set()
        self.receipts: list[dict] = []

    def splits_for(self, service_id: str) -> list[tuple[str, int]]:
        price = SERVICES[service_id]["price_stroops"]
        if self.platform:
            amounts = split_amounts(price, [9_000, 1_000])  # 90/10
            return [(self.provider, amounts[0]), (self.platform, amounts[1])]
        return [(self.provider, price)]

    def issue_nonce(self) -> int:
        with self._lock:
            nonce = random.randint(1, 2**31 - 1)
            while nonce in self._issued_nonces:
                nonce = random.randint(1, 2**31 - 1)
            self._issued_nonces.add(nonce)
            return nonce

    def consume_nonce(self, nonce: int) -> bool:
        with self._lock:
            if nonce in self._issued_nonces and nonce not in self._used_nonces:
                self._used_nonces.add(nonce)
                return True
            return False


def forecast_payload(city: str) -> dict:
    seed = int(hashlib.sha256(city.lower().encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)
    return {
        "city": city,
        "temp_c": round(rng.uniform(-5, 35), 1),
        "condition": rng.choice(["sunny", "cloudy", "rain", "windy", "clear"]),
        "wind_kph": round(rng.uniform(2, 40), 1),
        "source": "orbit402-demo-forecast",
    }


def sentiment_payload(text: str) -> dict:
    words = {w.strip(".,!?").lower() for w in text.split()}
    pos = len(words & POSITIVE)
    neg = len(words & NEGATIVE)
    score = (pos - neg) / max(1, pos + neg)
    return {"text": text, "score": round(score, 3), "positive_hits": pos,
            "negative_hits": neg, "source": "orbit402-demo-sentiment"}


def make_handler(state: GatewayState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quieter logs
            print(f"[gateway] {fmt % args}")

        def _send_json(self, code: int, payload: dict, extra: dict | None = None):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/api/quote":
                self._send_json(200, {
                    "network": "stellar-testnet",
                    "services": {
                        sid: {
                            "path": s["path"],
                            "price_stroops": s["price_stroops"],
                            "price_xlm": stroops_to_xlm(s["price_stroops"]),
                            "splits": [
                                {"destination": d, "stroops": a}
                                for d, a in state.splits_for(sid)
                            ],
                        }
                        for sid, s in SERVICES.items()
                    },
                })
                return

            service_id = PATH_TO_SERVICE.get(parsed.path)
            if service_id is None:
                self._send_json(404, {"error": "unknown path"})
                return

            tx_hash = self.headers.get("X-Payment-Tx")
            nonce_hdr = self.headers.get("X-Payment-Nonce")
            price = SERVICES[service_id]["price_stroops"]
            splits = state.splits_for(service_id)

            if not tx_hash or not nonce_hdr:
                nonce = state.issue_nonce()
                self._send_json(402, {
                    "error": "payment required",
                    "x402": {
                        "service": service_id,
                        "price_stroops": price,
                        "price_xlm": stroops_to_xlm(price),
                        "network": "stellar-testnet",
                        "nonce": nonce,
                        "memo": memo_for_nonce(nonce),
                        "splits": [
                            {"destination": d, "stroops": a} for d, a in splits
                        ],
                        "retry_headers": ["X-Payment-Tx", "X-Payment-Nonce"],
                    },
                }, extra={"X-Payment-Required": "stellar-testnet"})
                return

            try:
                nonce = int(nonce_hdr)
            except ValueError:
                self._send_json(400, {"error": "bad nonce"})
                return

            if not state.consume_nonce(nonce):
                self._send_json(402, {"error": "nonce unknown or already used"})
                return

            result = verify_payment(
                tx_hash=tx_hash,
                expected_destination=splits[0][0],
                expected_min_stroops=splits[0][1],
                expected_memo=memo_for_nonce(nonce),
            )
            if not result["ok"]:
                self._send_json(402, {"error": "payment verification failed",
                                       "detail": result.get("reason")})
                return

            if service_id == "forecast":
                data = forecast_payload(qs.get("city", ["Shanghai"])[0])
            else:
                data = sentiment_payload(qs.get("text", [""])[0])

            receipt = {
                "service": service_id,
                "tx_hash": tx_hash,
                "ledger": result["ledger"],
                "paid_stroops": price,
                "nonce": nonce,
            }
            state.receipts.append(receipt)
            self._send_json(200, {"data": data, "receipt": receipt})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Orbit402 x402 gateway (Stellar testnet)")
    parser.add_argument("--provider", required=True, help="provider Stellar address (G...)")
    parser.add_argument("--platform", default=None, help="optional platform fee address (10% split)")
    parser.add_argument("--port", type=int, default=8402)
    args = parser.parse_args()

    state = GatewayState(provider=args.provider, platform=args.platform)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    print(f"Orbit402 gateway on http://127.0.0.1:{args.port} provider={args.provider}")
    server.serve_forever()


if __name__ == "__main__":
    main()
