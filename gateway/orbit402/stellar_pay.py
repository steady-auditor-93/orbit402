"""Stellar testnet payment submission and Horizon verification.

Two settlement paths are supported:

1. **Classic payment** -- the agent sends an XLM payment whose memo is the
   gateway-issued nonce (``o402:<nonce>``). The gateway verifies the
   transaction on Horizon: destination, amount, memo, and that the
   transaction succeeded. Revenue splits are settled with multiple
   payment operations inside one atomic transaction.

2. **Soroban contract** -- the agent calls ``pay()`` on the Orbit402
   contract (see ``scripts/deploy.sh`` for the CLI flow). The contract
   enforces the delegation on-chain and emits a ``paid`` event.

This module implements path 1 with the official Stellar Python SDK.
Secrets are loaded from the caller's environment / local Stellar identity
files by the demo scripts; nothing secret is hard-coded here.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass

from stellar_sdk import (
    Asset,
    Keypair,
    Memo,
    Network,
    Server,
    TransactionBuilder,
)

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
NETWORK_PASSPHRASE = Network.TESTNET_NETWORK_PASSPHRASE


@dataclass
class PaymentResult:
    tx_hash: str
    ledger: int
    amount_stroops: int
    destination: str
    memo: str


def memo_for_nonce(nonce: int) -> str:
    return f"o402:{nonce}"


def fetch_account(server: Server, public_key: str):
    return server.load_account(public_key)


def current_ledger_seq(server: Server) -> int:
    data = server.ledgers().order(desc=True).limit(1).call()
    return int(data["_embedded"]["records"][0]["sequence"])


def pay_for_call(
    agent_keypair: Keypair,
    splits: list[tuple[str, int]],
    nonce: int,
    server: Server | None = None,
) -> PaymentResult:
    """Atomically pay `splits` = [(destination, stroops), ...] for one call.

    The transaction memo carries the gateway nonce so the gateway can bind
    the on-chain payment to exactly one HTTP request (replay-safe).
    """
    server = server or Server(HORIZON_TESTNET)
    account = server.load_account(agent_keypair.public_key)
    builder = TransactionBuilder(
        source_account=account,
        network_passphrase=NETWORK_PASSPHRASE,
        base_fee=100,
    )
    total = 0
    for destination, stroops in splits:
        if stroops <= 0:
            continue
        builder.append_payment_op(
            destination=destination,
            amount=f"{stroops / 10_000_000:.7f}",
            asset=Asset.native(),
        )
        total += stroops
    if total <= 0:
        raise ValueError("nothing to pay")
    builder.add_text_memo(memo_for_nonce(nonce))
    builder.set_timeout(180)
    tx = builder.build()
    tx.sign(agent_keypair)
    resp = server.submit_transaction(tx)
    return PaymentResult(
        tx_hash=resp["hash"],
        ledger=int(resp["ledger"]),
        amount_stroops=total,
        destination=splits[0][0],
        memo=memo_for_nonce(nonce),
    )


def verify_payment(
    tx_hash: str,
    expected_destination: str,
    expected_min_stroops: int,
    expected_memo: str,
    horizon_url: str = HORIZON_TESTNET,
) -> dict:
    """Verify a payment transaction on Horizon.

    Returns a dict with ``ok`` plus the evidence fields. Verification
    checks: transaction succeeded, memo matches, and the sum of native
    payment operations to `expected_destination` covers the price.
    """
    url = f"{horizon_url}/transactions/{tx_hash}"
    with urllib.request.urlopen(url, timeout=30) as r:
        tx = json.loads(r.read().decode())
    if not tx.get("successful"):
        return {"ok": False, "reason": "transaction not successful", "tx": tx}
    if tx.get("memo") != expected_memo:
        return {
            "ok": False,
            "reason": f"memo mismatch: {tx.get('memo')!r} != {expected_memo!r}",
            "tx": tx,
        }
    ops_url = f"{horizon_url}/transactions/{tx_hash}/operations"
    with urllib.request.urlopen(ops_url, timeout=30) as r:
        ops = json.loads(r.read().decode())["_embedded"]["records"]
    paid = 0
    for op in ops:
        if op.get("type") == "payment" and op.get("to") == expected_destination:
            paid += int(round(float(op["amount"]) * 10_000_000))
    if paid < expected_min_stroops:
        return {
            "ok": False,
            "reason": f"paid {paid} < required {expected_min_stroops}",
            "tx": tx,
        }
    return {
        "ok": True,
        "tx_hash": tx_hash,
        "ledger": tx.get("ledger"),
        "paid_stroops": paid,
        "memo": tx.get("memo"),
        "source_account": tx.get("source_account"),
    }
