# DoraHacks Submission Pack — Stellar Hacks: Full Orbit

> Fill-in material for the DoraHacks BUIDL form. Deadline: 2026-12-29 20:00 UTC.
> Repository must be public before submitting (see "GitHub push" below).

## Project name

Orbit402 — x402 Agent Payment Gateway on Stellar

## One-liner

Sell API calls to autonomous AI agents with HTTP 402, settled per-call on
Stellar inside owner-delegated spending budgets.

## Short description (BUIDL summary)

Orbit402 is an x402 payment gateway for the Stellar network. API providers
list per-call prices; AI agents discover the price from an HTTP 402
response, pay in XLM/stablecoins on Stellar testnet, and retry to collect
the data. Owners delegate bounded budgets (daily cap, per-call cap,
expiry, allowlist) to agent keys, enforced off-chain by the gateway and
on-chain by a Soroban contract that settles revenue splits atomically and
issues receipts. Working end-to-end today on testnet with real
transactions.

## Full description

AI agents need to buy data and compute autonomously, a few cents at a
time. Card rails cannot serve them: no card, no billing identity, fees
and minimums dwarf a $0.01 API call. The x402 pattern turns HTTP itself
into the checkout — `402 Payment Required` carries the quote, the agent
pays on-chain, then retries with payment proof.

Orbit402 brings x402 to Stellar, which fits agent micro-payments well:
~5 second finality, fractions-of-a-cent fees, native stablecoins, and
Soroban for programmable money.

**What we built**

1. **Soroban contract** (`contracts/orbit402`): providers register
   services with per-call prices and optional revenue splits (basis
   points, settled atomically, rounding-exact). Owners delegate budgets
   to agent keys — daily cap, per-call cap, expiry ledger. `pay()`
   enforces the delegation, rejects nonce replays, moves the token to
   split recipients, stores a receipt, and emits a `paid` event.
   7 unit tests cover caps, expiry, revocation, replay, and splits.
2. **HTTP gateway** (`gateway/`): returns 402 quotes with fresh nonces,
   verifies payments on Horizon (destination, amount, memo, success),
   then serves the paid API response with a receipt. Demo paid APIs:
   `/api/forecast` (0.05 XLM) and `/api/sentiment` (0.03 XLM).
3. **Autonomous agent client**: discovers prices, checks its delegation
   budget before paying (refuses over-budget quotes with no transaction
   sent), pays with the nonce bound in the transaction memo, retries,
   and collects data + receipt.

**Live on Stellar testnet** (real transactions, not mocks):
- Forecast purchase: https://stellar.expert/explorer/testnet/tx/38901b16eaafc439c08d9145f5aad3edb11f41288a870f1234b9b745589acd24
- Sentiment purchase: https://stellar.expert/explorer/testnet/tx/cfe0b41583d3ac169a20a867c000901bd820f6c2c0c7b77c6ccf1a27f0a7f1de
- Soroban contract: see `evidence/contract-id.txt` in the repo
  (deploy/register/delegate/pay hashes in `evidence/contract-evidence.json`)

**Why Stellar / 2026 themes**: agent payments (x402), smart-account
style budget delegation, stablecoin-ready pricing (any Stellar Asset
Contract token, USDC included), Soroban programmable settlement.

**Roadmap**: mainnet + USDC pricing, payment-channel streaming for
per-token LLM billing, agent reputation from on-chain receipts, x402
facilitator compatibility.

## Tags / tracks

Stellar, Soroban, x402, AI Agents, Agent Payments, Stablecoins,
Developer Tools, Payments, Smart Accounts / Delegation

## Demo instructions (for judges)

```bash
git clone <repo-url> && cd orbit402
pip install -r gateway/requirements.txt
python -m pytest tests/ -q            # 9 budget/split tests
python scripts/demo_e2e.py            # real testnet purchases + evidence
bash scripts/deploy.sh                # contract test/deploy/pay on testnet
```

No mainnet funds needed; the demo uses throwaway testnet identities and
Friendbot. Recorded evidence: `evidence/testnet-evidence.json`,
`evidence/contract-evidence.json`.

## GitHub push (run by main session browser/CLI)

Local repo is ready at `stellar-orbit/`. Create a public GitHub repo
named `orbit402` under account `steady-auditor-93`, then:

```bash
cd stellar-orbit
git init -b main
git add -A
git commit -m "Orbit402 — x402 agent payment gateway on Stellar (Stellar Hacks: Full Orbit)"
git remote add origin https://github.com/steady-auditor-93/orbit402.git
git push -u origin main
```

(If the repo name is taken, use `orbit402-stellar`.) Add a `.gitignore`
for `target/` before committing — included in the repo root.

## Submission checklist

- [ ] Public GitHub repo pushed, README renders, evidence files present
- [ ] DoraHacks BUIDL created: name, one-liner, description, tags above
- [ ] Repo URL + testnet evidence links pasted into BUIDL
- [ ] Demo video/screenshots (optional but recommended): 402 quote →
      payment → 200 response; contract invoke outputs
- [ ] Submit before 2026-12-29 20:00 UTC
- [ ] If placed top 10: Didit ID + selfie verification and W-8BEN by the
      payout recipient (post-award step)
