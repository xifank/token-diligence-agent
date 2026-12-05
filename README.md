# Token Due-Diligence Agent (Solana)

An autonomous research agent for the **CoinGecko Long Tail — AI Agents** track.

Give it a token — a CoinGecko coin id (`solana`) or a Solana mint address
(`JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN`) — and it produces a short
due-diligence memo in Markdown. The agent's core discipline: **every figure in
the memo is annotated with the API it came from and the time it was fetched**,
and risk flags (live mint/freeze authority, holder concentration, shallow
liquidity, dilution overhang, deep drawdown) are computed from the data, never
invented.

## Installation

Requirements: Python 3.10+ (standard library only — nothing to pip install).

```bash
git clone https://github.com/xifank/token-diligence-agent.git
cd token-diligence-agent
python3 diligence.py solana                       # by CoinGecko coin id
python3 diligence.py JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN   # by Solana mint
python3 diligence.py solana -o memo-solana.md     # write to a file
```

### Configuration (optional)

No API key is required — the agent runs end-to-end on the free tiers
(with built-in 429 backoff). To raise rate limits, copy `.env.example`
to `.env`, fill in your own key, and load it into your shell environment
before running:

```bash
cp .env.example .env        # then edit in your key
export $(grep -v '^#' .env | xargs)
```

`.env.example` documents every supported variable: `COINGECKO_API_KEY`
(CoinGecko Demo or hackathon Analyst key), `COINGECKO_API_BASE` (Pro API
host override) and `SOLANA_RPC_URL` (your own RPC endpoint). Keys are read
from the environment only and are never written to disk or output. Never
commit a real key.

## How CoinGecko API is used

CoinGecko data is the backbone of the market side of every memo:

- **CoinGecko public REST API** (`/coins/{id}`, `/coins/solana/contract/{address}`)
  for price, market cap, FDV, 24h volume, price-change windows, ATH drawdown,
  circulating-vs-total supply and categories.
- **Peer comparison**: the token's primary category is resolved through
  `/coins/categories/list`, then `/coins/markets?category=…` pulls the
  category's top tokens so the memo can benchmark market cap, 24h volume,
  volume/market-cap turnover and 7d change side by side.
- **Volatility check**: `/coins/{id}/market_chart` (90 days of prices) is
  turned into daily log returns; the memo reports the current 7d realized
  volatility and its percentile across all 7d windows in the period.
- **GeckoTerminal API** (CoinGecko's on-chain data product) for tokens that
  only exist on-chain: token price/FDV/volume and per-pool DEX liquidity on
  Solana (`/networks/solana/tokens/...`). DEX liquidity is also divided by
  CoinGecko market cap to produce the liquidity/market-cap risk ratio.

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

## Example output

Full sample memos produced by real runs (free tier, no key) are in
`examples/`:

- [Jupiter (JUP) by mint address](examples/memo-jup-mint.md) — peer table,
  volatility at the 91st percentile, liquidity/market cap 0.47%
- [Bonk (BONK) by mint address](examples/memo-bonk-mint.md)
- [dogwifhat (WIF) by mint address](examples/memo-wif-mint.md)
- [Solana (SOL) by coin id](examples/memo-solana-id.md)

## Screenshots

Rendered from the actual sample memos above:

![JUP due-diligence memo](screenshots/memo-jup.png)

![BONK due-diligence memo](screenshots/memo-bonk.png)

## What was built during the hackathon

Everything in this repo was built from scratch during the Long Tail
hackathon (December 2026).

## Attribution

Data powered by CoinGecko API and GeckoTerminal; on-chain data via Solana
public RPC.
