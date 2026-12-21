"""Deploy Orbit402 to Stellar testnet and run the on-chain demo flow.

Uses the official Stellar Python SDK against the Soroban testnet RPC
(works in environments where the stellar CLI cannot). Steps:

1. Upload the contract WASM (built by `stellar contract build`).
2. Create the contract instance.
3. `init(admin)` -> `register_service(forecast, 0.05 XLM, 90/10 split)`
   -> `delegate(agent budget)` -> `pay(agent, forecast, nonce=1001)`.
4. Read back `get_service`, `spent_today`, `get_receipt` via simulation.
5. Write `evidence/contract-evidence.json` + `evidence/contract-id.txt`.

Identities come from ~/.config/stellar/identity/{payer,payee,agent}.toml
(throwaway testnet keys; secrets are never printed).
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))

from stellar_sdk import (  # noqa: E402
    Asset,
    Keypair,
    Network,
    SorobanServer,
    TransactionBuilder,
    scval,
    xdr,
)
from stellar_sdk.soroban_rpc import GetTransactionStatus  # noqa: E402

RPC = "https://soroban-testnet.stellar.org"
PASSPHRASE = Network.TESTNET_NETWORK_PASSPHRASE
IDENTITY_DIR = Path.home() / ".config" / "stellar" / "identity"
WASM_PATH = ROOT / "contracts/orbit402/target/wasm32v1-none/release/orbit402.wasm"
EXPLORER_TX = "https://stellar.expert/explorer/testnet/tx/"
EXPLORER_CONTRACT = "https://stellar.expert/explorer/testnet/contract/"


def load_keypair(name: str) -> Keypair:
    data = tomllib.loads((IDENTITY_DIR / f"{name}.toml").read_text())
    return Keypair.from_mnemonic_phrase(data["seed_phrase"].strip())


class Deployer:
    def __init__(self) -> None:
        self.server = SorobanServer(RPC)
        self.evidence: dict = {"network": "stellar-testnet", "rpc": RPC, "txs": {}}

    def submit(self, keypair: Keypair, build_fn, label: str):
        account = self.server.load_account(keypair.public_key)
        tx = build_fn(
            TransactionBuilder(account, PASSPHRASE, base_fee=100)
        ).set_timeout(180).build()
        tx = self.server.prepare_transaction(tx)
        tx.sign(keypair)
        send = self.server.send_transaction(tx)
        if send.status.name == "ERROR":
            raise RuntimeError(f"{label}: send failed {send}")
        tx_hash = send.hash
        for _ in range(60):
            resp = self.server.get_transaction(tx_hash)
            if resp.status == GetTransactionStatus.SUCCESS:
                self.evidence["txs"][label] = {
                    "hash": tx_hash,
                    "ledger": resp.ledger,
                    "explorer": EXPLORER_TX + tx_hash,
                }
                print(f"{label}: SUCCESS {tx_hash} ledger={resp.ledger}")
                return resp
            if resp.status == GetTransactionStatus.FAILED:
                raise RuntimeError(f"{label}: tx failed {resp}")
            time.sleep(2)
        raise RuntimeError(f"{label}: tx not confirmed in time")

    def invoke(self, keypair, contract_id, fn, params, label):
        return self.submit(
            keypair,
            lambda b: b.append_invoke_contract_function_op(
                contract_id=contract_id, function_name=fn, parameters=params
            ),
            label,
        )

    def simulate_view(self, keypair, contract_id, fn, params):
        account = self.server.load_account(keypair.public_key)
        tx = (
            TransactionBuilder(account, PASSPHRASE, base_fee=100)
            .append_invoke_contract_function_op(
                contract_id=contract_id, function_name=fn, parameters=params
            )
            .set_timeout(60)
            .build()
        )
        sim = self.server.simulate_transaction(tx)
        if sim.error:
            raise RuntimeError(f"simulate {fn} failed: {sim.error}")
        retval = sim.results[0].xdr
        return scval.to_native(xdr.SCVal.from_xdr(retval))


def return_value(resp) -> object:
    meta = xdr.TransactionMeta.from_xdr(resp.result_meta_xdr)
    return scval.to_native(meta.v4.soroban_meta.return_value)


def main() -> None:
    payer = load_keypair("payer")
    payee = load_keypair("payee")
    agent = load_keypair("agent")
    d = Deployer()
    d.evidence["accounts"] = {
        "payer": payer.public_key,
        "payee": payee.public_key,
        "agent": agent.public_key,
    }

    wasm = WASM_PATH.read_bytes()
    wasm_hash = hashlib.sha256(wasm).digest()
    d.evidence["wasm_sha256"] = wasm_hash.hex()
    print(f"wasm {len(wasm)} bytes sha256={wasm_hash.hex()}")

    d.submit(payer, lambda b: b.append_upload_contract_wasm_op(wasm), "upload_wasm")

    resp = d.submit(
        payer,
        lambda b: b.append_create_contract_op(
            wasm_id=wasm_hash, address=payer.public_key
        ),
        "create_contract",
    )
    contract_id = return_value(resp)
    if hasattr(contract_id, "address"):
        contract_id = contract_id.address
    contract_id = str(contract_id)
    d.evidence["contract_id"] = contract_id
    d.evidence["contract_explorer"] = EXPLORER_CONTRACT + contract_id
    print("contract_id:", contract_id)

    native_sac = Asset.native().contract_id(PASSPHRASE)
    d.evidence["native_sac"] = native_sac
    print("native SAC:", native_sac)

    d.invoke(payer, contract_id, "init", [scval.to_address(payer.public_key)], "init")

    splits = scval.to_vec([
        scval.to_vec([scval.to_address(payee.public_key), scval.to_uint32(9000)]),
        scval.to_vec([scval.to_address(payer.public_key), scval.to_uint32(1000)]),
    ])
    d.invoke(payee, contract_id, "register_service", [
        scval.to_address(payee.public_key),
        scval.to_symbol("forecast"),
        scval.to_int128(500_000),
        scval.to_address(native_sac),
        splits,
    ], "register_service")

    latest = d.server.get_latest_ledger().sequence
    expiry = latest + 100_000
    d.evidence["delegation"] = {
        "daily_cap_stroops": 2_000_000,
        "per_call_cap_stroops": 1_000_000,
        "expiry_ledger": expiry,
    }
    d.invoke(payer, contract_id, "delegate", [
        scval.to_address(payer.public_key),
        scval.to_address(agent.public_key),
        scval.to_int128(2_000_000),
        scval.to_int128(1_000_000),
        scval.to_uint32(expiry),
    ], "delegate")

    resp = d.invoke(agent, contract_id, "pay", [
        scval.to_address(agent.public_key),
        scval.to_symbol("forecast"),
        scval.to_uint64(1001),
    ], "pay")
    receipt_id = return_value(resp)
    print("receipt_id:", receipt_id)

    service = d.simulate_view(payer, contract_id, "get_service",
                              [scval.to_symbol("forecast")])
    spent = d.simulate_view(payer, contract_id, "spent_today",
                            [scval.to_address(agent.public_key)])
    receipt = d.simulate_view(payer, contract_id, "get_receipt",
                              [scval.to_uint64(int(receipt_id))])
    d.evidence["views"] = {
        "service_total_calls": service.get("total_calls"),
        "service_total_earned_stroops": service.get("total_earned"),
        "agent_spent_today_stroops": spent,
        "receipt": {k: (str(v) if not isinstance(v, (int, str)) else v)
                    for k, v in receipt.items()},
    }
    print("views:", json.dumps(d.evidence["views"], indent=2, default=str))

    out = ROOT / "evidence" / "contract-evidence.json"
    out.write_text(json.dumps(d.evidence, indent=2, default=str))
    (ROOT / "evidence" / "contract-id.txt").write_text(contract_id + "\n")
    print("evidence:", out)


if __name__ == "__main__":
    main()
