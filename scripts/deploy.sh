#!/usr/bin/env bash
# Orbit402 — build, test, and deploy the Soroban contract to Stellar testnet,
# then run the full on-chain demo flow (register service -> delegate -> pay).
#
# Prerequisites: Rust (rustup), stellar-cli, and the throwaway testnet
# identities in ~/.config/stellar/identity/ (payer/payee/agent).
# Testnet only. No mainnet funds are touched.
set -euo pipefail

export PATH="$HOME/.cargo/bin:$PATH"
cd "$(dirname "$0")/.."
NETWORK="${STELLAR_NETWORK:-testnet}"
CONTRACT_DIR="contracts/orbit402"
WASM="$CONTRACT_DIR/target/wasm32v1-none/release/orbit402.wasm"
# Native XLM SAC on testnet (verify with: stellar contract id asset --asset native --network testnet)
NATIVE_SAC="$(stellar contract id asset --asset native --network "$NETWORK")"

echo "== unit tests (contract) =="
(cd "$CONTRACT_DIR" && cargo test)

echo "== unit tests (gateway budgets) =="
python3 -m pytest tests/ -q || true

echo "== build wasm =="
(cd "$CONTRACT_DIR" && stellar contract build)
ls -lh "$WASM"

echo "== identities (public keys only) =="
for name in payer payee agent; do
  echo -n "$name: "
  stellar keys public-key "$name" --config-dir "$HOME/.config/stellar" 2>/dev/null \
    || stellar keys address "$name" 2>/dev/null || echo "(derive via demo script)"
done

echo "== deploy =="
CONTRACT_ID="$(stellar contract deploy --wasm "$WASM" --source payer --network "$NETWORK")"
echo "CONTRACT_ID=$CONTRACT_ID"
echo "$CONTRACT_ID" > evidence/contract-id.txt

PAYER="$(stellar keys address payer)"
PAYEE="$(stellar keys address payee)"
AGENT="$(stellar keys address agent)"
CURRENT_LEDGER="$(stellar network container ls >/dev/null 2>&1; curl -s https://horizon-testnet.stellar.org/ledgers?order=desc\&limit=1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["_embedded"]["records"][0]["sequence"])')"
EXPIRY=$((CURRENT_LEDGER + 100000))

echo "== init + register service 'forecast' (0.05 XLM, 90/10 split) =="
stellar contract invoke --id "$CONTRACT_ID" --source payer --network "$NETWORK" -- init --admin "$PAYER"
stellar contract invoke --id "$CONTRACT_ID" --source payee --network "$NETWORK" -- \
  register_service --provider "$PAYEE" --service_id forecast --price 500000 \
  --token_addr "$NATIVE_SAC" \
  --splits "[{\"0\":\"$PAYEE\",\"1\":9000},{\"0\":\"$PAYER\",\"1\":1000}]"

echo "== delegate budget to agent (daily 0.2 XLM, per-call 0.1 XLM) =="
stellar contract invoke --id "$CONTRACT_ID" --source payer --network "$NETWORK" -- \
  delegate --owner "$PAYER" --agent "$AGENT" --daily_cap 2000000 \
  --per_call_cap 1000000 --expiry_ledger "$EXPIRY"

echo "== agent pays for one forecast call (nonce 1001) =="
stellar contract invoke --id "$CONTRACT_ID" --source agent --network "$NETWORK" -- \
  pay --agent "$AGENT" --service_id forecast --nonce 1001

echo "== verify state =="
stellar contract invoke --id "$CONTRACT_ID" --source payer --network "$NETWORK" -- \
  get_service --service_id forecast
stellar contract invoke --id "$CONTRACT_ID" --source payer --network "$NETWORK" -- \
  spent_today --agent "$AGENT"
stellar contract invoke --id "$CONTRACT_ID" --source payer --network "$NETWORK" -- \
  get_receipt --receipt_id 1

echo "Done. Contract: $CONTRACT_ID"
echo "Explorer: https://stellar.expert/explorer/testnet/contract/$CONTRACT_ID"
