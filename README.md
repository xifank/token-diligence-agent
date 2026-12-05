# Token Due-Diligence Agent (Solana)

An autonomous research agent for the **CoinGecko Long Tail — AI Agents** track.

Give it a token — a CoinGecko coin id (`solana`) or a Solana mint address
(`JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN`) — and it produces a short
due-diligence memo in Markdown. The agent's core discipline: **every figure in
the memo is annotated with the API it came from and the time it was fetched**,
and risk flags (live mint/freeze authority, holder concentration, shallow
liquidity, dilution overhang, deep drawdown) are computed from the data, never
invented.

## Quick start

```bash
python3 diligence.py solana                       # by CoinGecko coin id
python3 diligence.py JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN   # by Solana mint
python3 diligence.py solana -o memo-solana.md     # write to a file
```

No dependencies beyond Python 3.10+ (standard library only), no API key
required. See `examples/` for sample memos the agent produced.

## How CoinGecko API is used

CoinGecko data is the backbone of the market side of every memo:

- **CoinGecko public REST API** (`/coins/{id}`, `/coins/solana/contract/{address}`)
  for price, market cap, FDV, 24h volume, price-change windows, ATH drawdown,
  circulating-vs-total supply and categories.
- **GeckoTerminal API** (CoinGecko's on-chain data product) for tokens that
  only exist on-chain: token price/FDV/volume and per-pool DEX liquidity on
  Solana (`/networks/solana/tokens/...`).

The agent works on the free tiers; setting `COINGECKO_API_KEY` (Demo or the
hackathon Analyst key) raises the rate limits — see `.env.example`. Keys are
read from the environment only and are never written to disk or output.

## How Solana is used

Solana is used directly, not just as a data label:

- The agent calls the **Solana JSON RPC** (`getAccountInfo`,
  `getTokenLargestAccounts`) for the token's mint account.
- It **parses the SPL Token mint layout locally** (byte-level, in
  `diligence.py`) to determine whether the mint authority and freeze
  authority are still live — the two facts that decide whether supply can be
  inflated or holder accounts frozen.
- Holder concentration is computed from the 20 largest token accounts
  returned by the chain itself.

## Screenshots

_Screenshots of sample memos to be added before submission (required: 2–4)._

## What was built during the hackathon

Everything in this repo was built from scratch during the Long Tail
hackathon (December 2026).

## Attribution

Data powered by CoinGecko API and GeckoTerminal; on-chain data via Solana
public RPC.
