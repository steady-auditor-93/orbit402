# Orbit402 — x402 Agent Payment Gateway on Stellar

**Sell API calls to autonomous AI agents, settled per-call on Stellar.**
Orbit402 implements the HTTP **402 Payment Required** pattern (x402) for
the Stellar network: an agent hits a paid endpoint, receives a payment
quote, pays in XLM (or any Stellar asset) with the request nonce bound
to the transaction, and retries to collect the data — all inside a
spending budget its human owner delegated to it.

Built for **Stellar Hacks: Full Orbit** (Dec 2026). Everything below runs
on Stellar **testnet** with real transactions — see
[Live evidence](#live-testnet-evidence).

## Why this exists

AI agents increasingly need to buy data and compute autonomously: a
forecast here, a sentiment score there, a few cents at a time. Card
rails don't work for agents (no card, no billing identity, minimums and
fees dwarf a $0.01 call). x402 turns HTTP itself into the checkout:
`402` + quote → pay → retry → data. Stellar is a natural settlement
layer — ~5s finality, fractions-of-a-cent fees, native stablecoins, and
Soroban smart contracts for programmable budgets.

Orbit402 adds the piece agents actually need to be safe with money:
**delegated budgets**. An owner grants an agent key a daily cap, a
per-call cap, an expiry, and a service allowlist. The agent can buy on
its own, but can never overspend — enforced both off-chain (gateway
pre-checks) and on-chain (the Soroban contract rejects violations).

## How it works

```
Agent                     Gateway (HTTP)                Stellar testnet
  │  GET /api/forecast        │                              │
  │──────────────────────────▶│                              │
  │  402 + quote {price,      │                              │
  │  splits, nonce, memo}     │                              │
  │◀──────────────────────────│                              │
  │  check delegation budget  │                              │
  │  pay (memo = o402:nonce)  │                              │
  │─────────────────────────────────────────────────────────▶│
  │  GET + X-Payment-Tx       │   verify on Horizon          │
  │──────────────────────────▶│─────────────────────────────▶│
  │  200 {data, receipt}      │                              │
  │◀──────────────────────────│                              │
```

Two settlement paths, both live:

1. **Classic payment** — one atomic transaction with a payment
   operation per revenue-split recipient (e.g. 90% provider / 10%
   platform), memo `o402:<nonce>` binds payment ↔ HTTP request.
   The gateway verifies destination, amount, memo, and success on
   Horizon before serving data.
2. **Soroban contract** (`contracts/orbit402`) — `pay()` enforces the
   delegation on-chain (caps, expiry, replay protection), settles the
   split, stores a receipt, and emits a `paid` event.

## What's in the repo

| Path | What |
|---|---|
| `contracts/orbit402/` | Soroban contract: service registry, revenue splits, budget delegation, `pay()` + receipts, 7 unit tests |
| `gateway/orbit402/gateway.py` | HTTP x402 gateway: 402 quotes, Horizon verification, paid demo APIs (`/api/forecast`, `/api/sentiment`) |
| `gateway/orbit402/agent_client.py` | Autonomous agent: discovers price, checks budget, pays, retries, collects receipt |
| `gateway/orbit402/budgets.py` | Delegation/budget logic (off-chain mirror of contract rules) |
| `gateway/orbit402/stellar_pay.py` | Payment submission + Horizon verification via the official Stellar Python SDK |
| `scripts/demo_e2e.py` | End-to-end demo producing real testnet transactions + `evidence/testnet-evidence.json` |
| `scripts/deploy.sh` | Build, test, deploy contract to testnet, run the on-chain flow |
| `tests/` | Budget/split unit tests (9 tests, no network) |
| `evidence/` | Recorded testnet evidence (tx hashes, contract id) |

## Live testnet evidence

Accounts (testnet, throwaway demo identities):

- Owner / platform: `GAUFKZQD5YO447YMQLFICD7BUXHBOGXB6J6CXVFOAT3VGWNPVGU3UB5B`
- API provider: `GDKQMONLDPSI5CGEMDXFDZEK2N6VOMYIHH7XHMEXUSUAUQZXCIENOUN4`
- Agent: `GDTUBOBC5JNTKNEW3G3365YL66CC3Y6AIA72VER4EKNOGLXBB44COTYU`

End-to-end purchases (agent → gateway, 90/10 split, memo-bound):

| Service | Price | Transaction |
|---|---|---|
| forecast | 0.05 XLM | [38901b16…acd24](https://stellar.expert/explorer/testnet/tx/38901b16eaafc439c08d9145f5aad3edb11f41288a870f1234b9b745589acd24) (ledger 6372141) |
| sentiment | 0.03 XLM | [cfe0b415…f1de](https://stellar.expert/explorer/testnet/tx/cfe0b41583d3ac169a20a867c000901bd820f6c2c0c7b77c6ccf1a27f0a7f1de) (ledger 6372143) |

Soroban contract: [`CAQGMH33BFDMYEY7NSJ5GLW2GOFBFNYYMFJLUHOLB7PRZFAVH5EPO3J6`](https://stellar.expert/explorer/testnet/contract/CAQGMH33BFDMYEY7NSJ5GLW2GOFBFNYYMFJLUHOLB7PRZFAVH5EPO3J6)
— full on-chain flow recorded in `evidence/contract-evidence.json`:
upload WASM → create contract → `init` → `register_service` (forecast,
0.05 XLM, 90/10 split) → `delegate` (agent budget) →
[`pay` tx 9142b0b3…cfd8](https://stellar.expert/explorer/testnet/tx/9142b0b3619f6cc9f775d2ee9e4af901f395602177c8054e0ccde640f355cfd8)
(ledger 6372321, receipt #1, agent spent-today 500000 stroops).

The demo also proves the guardrail: an agent mandate capped at
0.01 XLM/call **refuses** the 0.05 XLM forecast before sending any
transaction (`over_budget_refusal` in the evidence file).

## Run it yourself

Prerequisites: Python 3.11+, Rust + `stellar` CLI (for the contract),
funded testnet identities at `~/.config/stellar/identity/{payer,payee,agent}.toml`
(create with `stellar keys generate payer --fund --network testnet`, etc.).

```bash
# 1. Gateway unit tests (no network)
pip install -r gateway/requirements.txt
python -m pytest tests/ -q

# 2. End-to-end demo (real testnet transactions)
python scripts/demo_e2e.py

# 3. Soroban contract: test, deploy, on-chain flow
bash scripts/deploy.sh          # stellar CLI path
python scripts/deploy_contract.py   # equivalent SDK/RPC path (used for the recorded evidence)

# 4. Or run the pieces manually
python -m orbit402.gateway --provider G... --platform G... --port 8402
curl -s localhost:8402/api/quote
curl -s "localhost:8402/api/forecast?city=Shanghai"   # -> 402 + quote
```

## Design notes

- **Replay safety**: every quote carries a fresh nonce; the gateway
  consumes it once, the contract stores used nonces per agent. A payment
  can unlock exactly one response.
- **Atomic splits**: revenue shares settle in a single transaction /
  single `pay()` call; the last recipient absorbs rounding so shares
  always sum to the price to the stroop.
- **Budget days** are UTC days (`ledger timestamp / 86400`), matching
  between contract and gateway.
- **Asset-agnostic**: the contract takes any Stellar Asset Contract
  token (native XLM SAC used in the demo; USDC SAC works identically),
  so providers can price in stablecoins.
- **No custodial risk**: funds move agent → provider directly; the
  gateway never holds keys or balances.

## Roadmap

- Mainnet deployment + USDC pricing; SEP-41 token support in gateway
- Streaming micro-payments (payment channels) for per-token LLM billing
- Agent identity via Stellar accounts + on-chain reputation from receipts
- x402 facilitator compatibility layer for cross-chain agent traffic

## License

MIT
