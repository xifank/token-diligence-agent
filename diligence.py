#!/usr/bin/env python3
"""Solana Token Due-Diligence Agent.

Give it a CoinGecko coin id (e.g. `solana`) or a Solana mint address
(e.g. `JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN`) and it writes a short
due-diligence memo in Markdown. Every figure in the memo is annotated with
the API it came from and the time it was fetched, so a reader can trace
each number back to its source.

Data sources (all free tiers, no key required):
  * CoinGecko public API      - market data, price history, categories
  * GeckoTerminal public API  - Solana DEX pools / on-chain token data
                                (CoinGecko's on-chain data product)
  * Solana public RPC         - token supply, largest holders,
                                mint / freeze authority (parsed locally)

Optional: set COINGECKO_API_KEY (Demo or Analyst) to raise rate limits.
Stdlib only. Python 3.10+.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

CG_BASE = os.environ.get("COINGECKO_API_BASE", "https://api.coingecko.com/api/v3")
CG_KEY = os.environ.get("COINGECKO_API_KEY", "")
GT_BASE = "https://api.geckoterminal.com/api/v2"
RPC_URL = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")

UA = {"User-Agent": "token-diligence-agent/0.1 (Superteam Long Tail hackathon)"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get_json(url: str, headers: dict | None = None, retries: int = 4):
    """GET JSON with gentle retry/backoff for public rate limits."""
    hdrs = dict(UA)
    if headers:
        hdrs.update(headers)
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 503) and attempt < retries - 1:
                time.sleep(10 * (2 ** attempt))
                continue
            raise
        except Exception as e:  # network hiccup
            last_err = e
            if attempt < retries - 1:
                time.sleep(5 * (2 ** attempt))
                continue
            raise
    raise last_err  # pragma: no cover


def cg_get(path: str):
    headers = {}
    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY
    return http_get_json(CG_BASE + path, headers=headers)


def rpc(method: str, params: list, retries: int = 4):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                RPC_URL, data=payload, headers={**UA, "Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode())
            if "error" in data:
                raise RuntimeError(f"RPC {method} error: {data['error']}")
            return data["result"]
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 503) and attempt < retries - 1:
                time.sleep(5 * (2 ** attempt))
                continue
            raise
    raise last_err  # pragma: no cover


# ---------------------------------------------------------------- mint parsing

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n > 0:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = 0
    for b in raw:
        if b == 0:
            pad += 1
        else:
            break
    return "1" * pad + (out or "")


def parse_mint_account(data_b64: str) -> dict:
    """Parse an SPL Token Mint account (base64) -> authorities + supply."""
    raw = base64.b64decode(data_b64)
    # Layout: mint_authority COption<Pubkey> (4+32), supply u64 (8),
    # decimals u8 (1), is_initialized bool (1), freeze_authority COption (4+32)
    mint_tag = struct.unpack_from("<I", raw, 0)[0]
    mint_auth = b58encode(raw[4:36]) if mint_tag == 1 else None
    supply = struct.unpack_from("<Q", raw, 36)[0]
    decimals = raw[44]
    freeze_tag = struct.unpack_from("<I", raw, 46)[0]
    freeze_auth = b58encode(raw[50:82]) if freeze_tag == 1 else None
    return {
        "mint_authority": mint_auth,
        "freeze_authority": freeze_auth,
        "supply_raw": supply,
        "decimals": decimals,
    }


def is_mint_address(s: str) -> bool:
    return 32 <= len(s) <= 44 and all(c in _B58 for c in s) and not s.islower()


# ------------------------------------------------------------------- sections

def fmt_usd(x, digits=4):
    if x is None:
        return "n/a"
    if x >= 1:
        return f"${x:,.2f}"
    return f"${x:.{digits}f}"


def section_coin_id(coin_id: str) -> tuple[str, list[str]]:
    """CoinGecko coin-id path. Returns (markdown, flags)."""
    lines, flags = [], []
    fetched = now_iso()
    coin = cg_get(
        f"/coins/{coin_id}?localization=false&tickers=false&market_data=true"
        f"&community_data=false&developer_data=false"
    )
    md = coin.get("market_data") or {}
    name = coin.get("name", coin_id)
    symbol = (coin.get("symbol") or "").upper()
    lines.append(f"# Due-diligence memo: {name} ({symbol})")
    lines.append("")
    lines.append(f"_Generated {fetched} by token-diligence-agent. Every figure names its source._")
    lines.append("")
    lines.append("## Market snapshot")
    lines.append(f"- Price: **{fmt_usd(md.get('current_price', {}).get('usd'))}** "
                 f"(CoinGecko /coins/{coin_id}, {fetched})")
    lines.append(f"- Market cap: **{fmt_usd(md.get('market_cap', {}).get('usd'), 0)}** "
                 f"(rank #{md.get('market_cap_rank')}, CoinGecko, {fetched})")
    lines.append(f"- Fully diluted valuation: {fmt_usd(md.get('fully_diluted_valuation', {}).get('usd'), 0)} "
                 f"(CoinGecko, {fetched})")
    lines.append(f"- 24h volume: {fmt_usd(md.get('total_volume', {}).get('usd'), 0)} (CoinGecko, {fetched})")
    for span in ("24h", "7d", "30d"):
        v = md.get(f"price_change_percentage_{span}")
        if v is not None:
            lines.append(f"- Price change {span}: {v:+.2f}% (CoinGecko, {fetched})")
    ath = md.get("ath", {}).get("usd")
    price = md.get("current_price", {}).get("usd")
    if ath and price:
        dd = (price / ath - 1) * 100
        lines.append(f"- Drawdown from ATH ({fmt_usd(ath)}): {dd:.1f}% (computed from CoinGecko market_data, {fetched})")
        if dd < -80:
            flags.append(f"Price is {abs(dd):.0f}% below its all-time high — long post-peak drawdown.")
    circ = md.get("circulating_supply")
    total = md.get("total_supply")
    if circ and total:
        share = circ / total * 100
        lines.append(f"- Circulating / total supply: {share:.1f}% "
                     f"({circ:,.0f} of {total:,.0f}, CoinGecko, {fetched})")
        if share < 40:
            flags.append(f"Only {share:.0f}% of total supply circulates — large future unlock/dilution overhang.")
    cats = [c for c in (coin.get("categories") or []) if c][:5]
    if cats:
        lines.append(f"- Categories: {', '.join(cats)} (CoinGecko, {fetched})")
    platforms = coin.get("platforms") or {}
    sol_mint = platforms.get("solana")
    if sol_mint:
        lines.append("")
        lines.extend(section_onchain(sol_mint, flags, header="## On-chain checks (Solana)"))
    return "\n".join(lines), flags


def section_onchain(mint: str, flags: list[str], header: str = "## On-chain checks (Solana)") -> list[str]:
    lines = [header]
    fetched = now_iso()
    acct = rpc("getAccountInfo", [mint, {"encoding": "base64"}])
    value = (acct or {}).get("value")
    if not value:
        lines.append(f"- Mint account not found on Solana mainnet (RPC getAccountInfo, {fetched}).")
        flags.append("Mint account not found via public RPC — verify the address.")
        return lines
    info = parse_mint_account(value["data"][0])
    supply_ui = info["supply_raw"] / (10 ** info["decimals"])
    lines.append(f"- Mint: `{mint}`")
    lines.append(f"- Supply: {supply_ui:,.2f} (decimals {info['decimals']}) "
                 f"(Solana RPC getAccountInfo, parsed locally, {fetched})")
    if info["mint_authority"]:
        lines.append(f"- ⚠️ **Mint authority still live**: `{info['mint_authority']}` can mint new supply at any time.")
        flags.append("Mint authority is still live — supply can be inflated by the authority holder.")
    else:
        lines.append("- ✅ Mint authority: revoked / never set (supply is fixed).")
    if info["freeze_authority"]:
        lines.append(f"- ⚠️ **Freeze authority still live**: `{info['freeze_authority']}` can freeze holder accounts.")
        flags.append("Freeze authority is still live — holder accounts can be frozen.")
    else:
        lines.append("- ✅ Freeze authority: revoked / never set.")
    try:
        largest = rpc("getTokenLargestAccounts", [mint], retries=3)
    except Exception:
        lines.append("- Holder concentration: public RPC rate-limited this run (not shown).")
        return lines
    accounts = (largest or {}).get("value") or []
    if accounts and supply_ui > 0:
        shares = []
        for a in accounts[:10]:
            amt = a.get("uiAmount")
            if amt is not None:
                shares.append(amt / supply_ui * 100)
        top10 = sum(shares)
        lines.append(f"- Top-10 holder concentration: **{top10:.1f}%** of supply "
                     f"(Solana RPC getTokenLargestAccounts, {fetched}; includes exchange/program wallets)")
        if top10 > 60:
            flags.append(f"Top-10 accounts hold {top10:.0f}% of supply — high concentration (check if these are exchange/vesting wallets).")
    return lines


def section_mint(mint: str) -> tuple[str, list[str]]:
    """Solana mint-address path: CoinGecko (if listed) + GeckoTerminal + RPC.

    Each source degrades gracefully: a rate-limited source is reported in
    the memo instead of failing the whole run.
    """
    lines, flags = [], []
    fetched = now_iso()
    name, symbol = "Unknown token", "?"
    cg = None
    try:
        cg = cg_get(f"/coins/solana/contract/{mint}?localization=false&tickers=false"
                    f"&market_data=true&community_data=false&developer_data=false")
        name = cg.get("name") or name
        symbol = (cg.get("symbol") or symbol).upper()
    except Exception:
        cg = None
    gt_attrs = {}
    try:
        tok = http_get_json(f"{GT_BASE}/networks/solana/tokens/{mint}", retries=2)
        gt_attrs = ((tok.get("data") or {}).get("attributes") or {})
        if name == "Unknown token":
            name = gt_attrs.get("name") or name
            symbol = (gt_attrs.get("symbol") or symbol).upper()
    except Exception:
        gt_attrs = {}

    lines.append(f"# Due-diligence memo: {name} ({symbol})")
    lines.append("")
    lines.append(f"_Generated {fetched} by token-diligence-agent. Every figure names its source._")
    lines.append("")
    lines.append("## Market snapshot")
    if cg:
        md = cg.get("market_data") or {}
        lines.append(f"- Listed on CoinGecko as **{cg.get('name')}** (id `{cg.get('id')}`, "
                     f"market cap rank #{md.get('market_cap_rank')}, {fetched})")
        lines.append(f"- Price: **{fmt_usd(md.get('current_price', {}).get('usd'))}** "
                     f"(CoinGecko /coins/solana/contract, {fetched})")
        lines.append(f"- Market cap: {fmt_usd(md.get('market_cap', {}).get('usd'), 0)} "
                     f"| FDV: {fmt_usd(md.get('fully_diluted_valuation', {}).get('usd'), 0)} "
                     f"| 24h volume: {fmt_usd(md.get('total_volume', {}).get('usd'), 0)} (CoinGecko, {fetched})")
        for span in ("24h", "7d", "30d"):
            v = md.get(f"price_change_percentage_{span}")
            if v is not None:
                lines.append(f"- Price change {span}: {v:+.2f}% (CoinGecko, {fetched})")
    if gt_attrs:
        if gt_attrs.get("price_usd"):
            lines.append(f"- On-chain price: {fmt_usd(float(gt_attrs['price_usd']))} "
                         f"(GeckoTerminal /networks/solana/tokens, {fetched})")
        vol = (gt_attrs.get("volume_usd") or {}).get("h24")
        if vol:
            lines.append(f"- 24h DEX volume: {fmt_usd(float(vol), 0)} (GeckoTerminal, {fetched})")
    elif not cg:
        lines.append("- Market data temporarily unavailable: both CoinGecko and GeckoTerminal "
                     "rate-limited this run. On-chain checks below are unaffected.")
        flags.append("Market-data sources were rate-limited during this run — re-run for a full memo.")
    if not cg and gt_attrs:
        lines.append(f"- Not listed as a tracked coin on CoinGecko (checked /coins/solana/contract, {fetched}) "
                     "— typical for very long-tail tokens.")
    # DEX liquidity via GeckoTerminal pools (best effort)
    try:
        pools = http_get_json(f"{GT_BASE}/networks/solana/tokens/{mint}/pools?page=1", retries=2)
        pool_rows = pools.get("data") or []
        total_liq = 0.0
        for p in pool_rows:
            pa = p.get("attributes") or {}
            try:
                total_liq += float(pa.get("reserve_in_usd") or 0)
            except (TypeError, ValueError):
                pass
        if pool_rows:
            lines.append(f"- DEX liquidity (top {len(pool_rows)} pools): {fmt_usd(total_liq, 0)} "
                         f"(GeckoTerminal token pools, {fetched})")
            if total_liq < 50_000:
                flags.append(f"Shallow DEX liquidity (${total_liq:,.0f} across top pools) — high slippage / exit risk.")
    except Exception:
        lines.append("- DEX liquidity: GeckoTerminal rate-limited this run (not shown).")
    lines.append("")
    lines.extend(section_onchain(mint, flags))
    return "\n".join(lines), flags


def main() -> int:
    ap = argparse.ArgumentParser(description="Solana token due-diligence agent")
    ap.add_argument("target", help="CoinGecko coin id (e.g. solana) or Solana mint address")
    ap.add_argument("-o", "--out", help="Write memo to this file (default: stdout)")
    args = ap.parse_args()

    try:
        if is_mint_address(args.target):
            memo, flags = section_mint(args.target)
        else:
            memo, flags = section_coin_id(args.target)
    except urllib.error.HTTPError as e:
        print(f"error: upstream API returned HTTP {e.code} for {args.target!r}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    memo += "\n\n## Risk flags\n"
    if flags:
        memo += "\n".join(f"- {f}" for f in flags)
    else:
        memo += "- No automatic red flags triggered by the checks above. This is not investment advice; verify independently."
    memo += "\n\n_Data powered by CoinGecko API and GeckoTerminal; on-chain data via Solana public RPC._\n"

    if args.out:
        with open(args.out, "w") as f:
            f.write(memo)
        print(f"wrote {args.out}")
    else:
        print(memo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
