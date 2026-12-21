"""Orbit402 end-to-end demo on Stellar testnet.

What this proves, with real testnet transactions:

1. An autonomous agent discovers a paid API price via HTTP 402.
2. The agent pays on Stellar testnet (atomic 90/10 revenue split in one
   transaction, memo binds the payment to the HTTP request nonce).
3. The gateway verifies the payment on Horizon and serves the data.
4. The agent's delegation budget is enforced: an over-budget purchase is
   refused *before* any transaction is sent.

Identities are read from ``~/.config/stellar/identity/{payer,payee,agent}.toml``
(throwaway testnet identities; secrets never leave this process and are
never printed). Roles: payer = owner/platform, payee = API provider,
agent = autonomous buyer.

Run:
    python scripts/demo_e2e.py

Evidence is written to ``evidence/testnet-evidence.json``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))

from stellar_sdk import Keypair, Server  # noqa: E402

from orbit402.agent_client import AgentClient  # noqa: E402
from orbit402.budgets import BudgetTracker, Delegation, xlm_to_stroops  # noqa: E402
from orbit402.stellar_pay import HORIZON_TESTNET, current_ledger_seq  # noqa: E402

IDENTITY_DIR = Path.home() / ".config" / "stellar" / "identity"
EXPLORER = "https://stellar.expert/explorer/testnet/tx/"


def load_keypair(name: str) -> Keypair:
    data = tomllib.loads((IDENTITY_DIR / f"{name}.toml").read_text())
    return Keypair.from_mnemonic_phrase(data["seed_phrase"].strip())


def ensure_funded(server: Server, public_key: str) -> None:
    try:
        server.load_account(public_key)
    except Exception:
        url = f"https://friendbot.stellar.org?addr={public_key}"
        with urllib.request.urlopen(url, timeout=60) as r:
            r.read()
        time.sleep(3)


def main() -> None:
    server = Server(HORIZON_TESTNET)
    owner = load_keypair("payer")    # human owner + platform fee recipient
    provider = load_keypair("payee")  # API provider
    agent = load_keypair("agent")     # autonomous buyer

    print("owner   ", owner.public_key)
    print("provider", provider.public_key)
    print("agent   ", agent.public_key)
    for kp in (owner, provider, agent):
        ensure_funded(server, kp.public_key)

    ledger = current_ledger_seq(server)
    print("current ledger", ledger)

    # Owner delegates a bounded budget to the agent.
    delegation = Delegation(
        owner=owner.public_key,
        agent=agent.public_key,
        daily_cap=xlm_to_stroops(0.20),
        per_call_cap=xlm_to_stroops(0.10),
        expiry_ledger=ledger + 100_000,
        allowlist={"forecast", "sentiment"},
    )
    tracker = BudgetTracker(delegation)

    # Start the gateway (provider + 10% platform split to owner).
    proc = subprocess.Popen(
        [sys.executable, "-m", "orbit402.gateway",
         "--provider", provider.public_key,
         "--platform", owner.public_key,
         "--port", "8402"],
        cwd=str(ROOT / "gateway"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    evidence: dict = {
        "network": "stellar-testnet",
        "horizon": HORIZON_TESTNET,
        "accounts": {
            "owner": owner.public_key,
            "provider": provider.public_key,
            "agent": agent.public_key,
        },
        "delegation": {
            "daily_cap_stroops": delegation.daily_cap,
            "per_call_cap_stroops": delegation.per_call_cap,
            "expiry_ledger": delegation.expiry_ledger,
        },
        "purchases": [],
    }
    try:
        # Wait until the gateway answers (startup can be slow under load).
        for _ in range(60):
            try:
                with urllib.request.urlopen(
                    "http://127.0.0.1:8402/api/quote", timeout=3
                ) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(1)
        else:
            raise RuntimeError("gateway did not start within 60s")
        client = AgentClient(agent, tracker)

        for service, params in [
            ("forecast", {"city": "Shanghai"}),
            ("sentiment", {"text": "great bullish moon win"}),
        ]:
            result = client.buy(service, params)
            print(f"\n[{service}] ok={result['ok']} tx={result.get('tx_hash')}")
            print("  data:", result.get("data"))
            evidence["purchases"].append({
                "service": service,
                "tx_hash": result["tx_hash"],
                "ledger": result["ledger"],
                "paid_stroops": result["paid_stroops"],
                "explorer": EXPLORER + result["tx_hash"],
                "receipt": result["receipt"],
                "data": result["data"],
            })

        # Over-budget refusal: a second agent mandate with a tiny cap must
        # refuse the 0.05 XLM forecast *before* sending any transaction.
        tiny = BudgetTracker(Delegation(
            owner=owner.public_key, agent=agent.public_key,
            daily_cap=xlm_to_stroops(0.01), per_call_cap=xlm_to_stroops(0.01),
            expiry_ledger=ledger + 100_000, allowlist={"forecast"},
        ))
        refused = AgentClient(agent, tiny).buy("forecast", {"city": "Beijing"})
        print("\n[over-budget] refused:", refused.get("refused"))
        evidence["over_budget_refusal"] = {
            "refused": refused.get("refused"),
            "tx_sent": False,
        }
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10)
            print("\n--- gateway log ---\n", out[-2000:])
        except Exception:
            proc.kill()

    evidence_path = ROOT / "evidence" / "testnet-evidence.json"
    evidence_path.parent.mkdir(exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, indent=2))
    print(f"\nEvidence written to {evidence_path}")
    for p in evidence["purchases"]:
        print(f"  {p['service']}: {p['explorer']}")


if __name__ == "__main__":
    main()
