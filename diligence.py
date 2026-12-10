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
CG_BASE_EXPLICIT = "COINGECKO_API_BASE" in os.environ
CG_ROUTE = None  # cached (base, header-name) once a route answers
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


def _cg_routes():
    """(base, header-name) candidates for this key, in try order.

    Analyst/Pro keys only work on pro-api.coingecko.com with
    x-cg-pro-api-key; Demo keys only work on the public host with
    x-cg-demo-api-key — and CoinGecko issues both in the same format,
    so the key alone cannot tell them apart. When the host is pinned
    via COINGECKO_API_BASE there is exactly one route; otherwise try
    the pro route first and fall back to the public route on 401/403.
    """
    if not CG_KEY:
        return [(CG_BASE, None)]
    if CG_BASE_EXPLICIT:
        header = "x-cg-pro-api-key" if "pro-api.coingecko.com" in CG_BASE else "x-cg-demo-api-key"
        return [(CG_BASE, header)]
    return [
        ("https://pro-api.coingecko.com/api/v3", "x-cg-pro-api-key"),
        ("https://api.coingecko.com/api/v3", "x-cg-demo-api-key"),
    ]


def cg_get(path: str):
    global CG_ROUTE
    routes = [CG_ROUTE] if CG_ROUTE else _cg_routes()
    last_err = None
    for base, header in routes:
        headers = {header: CG_KEY} if header else {}
        try:
            result = http_get_json(base + path, headers=headers)
        except urllib.error.HTTPError as e:
            # Wrong key type for this host (e.g. an Analyst key sent as a
            # demo key): try the other route instead of failing outright.
            if e.code in (401, 403) and CG_ROUTE is None and len(routes) > 1:
                last_err = e
                continue
            raise
        except urllib.error.URLError as e:
            # Pro host unreachable from this network (e.g. egress proxy
            # refuses the tunnel): fall back to the public host the same way.
            if CG_ROUTE is None and len(routes) > 1:
                last_err = e
                continue
            raise
        CG_ROUTE = (base, header)
        return result
    raise last_err  # pragma: no cover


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


def gt_liquidity(mint: str):
    """Total reserve across the token's top GeckoTerminal pools.

    Returns (total_usd, n_pools) or None when GeckoTerminal is unreachable.
    """
    try:
        pools = http_get_json(f"{GT_BASE}/networks/solana/tokens/{mint}/pools?page=1", retries=2)
    except Exception:
        return None
    rows = pools.get("data") or []
    total = 0.0
    for p in rows:
        try:
            total += float((p.get("attributes") or {}).get("reserve_in_usd") or 0)
        except (TypeError, ValueError):
            pass
    return total, len(rows)


def liquidity_lines(mint: str, mcap, flags: list[str], fetched: str) -> list[str]:
    """DEX liquidity lines + shallow-liquidity and liquidity/mcap risk flags."""
    got = gt_liquidity(mint)
    if got is None:
        return ["- DEX liquidity: GeckoTerminal rate-limited this run (not shown)."]
    total_liq, n = got
    lines = [f"- DEX liquidity (top {n} pools): {fmt_usd(total_liq, 0)} "
             f"(GeckoTerminal token pools, {fetched})"]
    if total_liq < 50_000:
        flags.append(f"Shallow DEX liquidity (${total_liq:,.0f} across top pools) — high slippage / exit risk.")
    if mcap:
        ratio = total_liq / mcap * 100
        lines.append(f"- Liquidity / market cap: {ratio:.2f}% (computed from GeckoTerminal "
                     f"liquidity and CoinGecko market cap, {fetched})")
        if ratio < 1:
            flags.append(f"DEX liquidity is only {ratio:.2f}% of market cap — thin exit liquidity relative to valuation.")
    return lines


def section_peers(coin: dict, flags: list[str]) -> list[str]:
    """Compare the token with the top of its primary CoinGecko category."""
    lines = ["## Peer comparison"]
    fetched = now_iso()
    cats = [c for c in (coin.get("categories") or []) if c]
    if not cats:
        lines.append(f"- No CoinGecko category on file for this token ({fetched}); peer set unavailable.")
        return lines
    try:
        cmap = {c["name"]: c["category_id"] for c in cg_get("/coins/categories/list")}
    except Exception:
        cmap = {}
    slug = cmap.get(cats[0])
    if not slug:
        lines.append(f"- Category '{cats[0]}' could not be mapped to a CoinGecko category id ({fetched}).")
        return lines
    try:
        markets = cg_get(f"/coins/markets?vs_currency=usd&category={slug}&order=market_cap_desc"
                         f"&per_page=10&page=1&sparkline=false&price_change_percentage=7d")
    except Exception:
        lines.append(f"- Peer data rate-limited this run (CoinGecko /coins/markets?category={slug}, {fetched}).")
        return lines

    def row(r, bold=False):
        mc = r.get("market_cap") or 0
        vol = r.get("total_volume") or 0
        turn = f"{vol / mc:.2f}x" if mc else "n/a"
        nm = f"{r.get('name')} ({(r.get('symbol') or '').upper()})"
        if bold:
            nm = f"**{nm}**"
        chg = r.get("price_change_percentage_7d_in_currency")
        chg_s = f"{chg:+.1f}%" if chg is not None else "n/a"
        return f"| {nm} | {fmt_usd(mc, 0)} | {fmt_usd(vol, 0)} | {turn} | {chg_s} |"

    tid = coin.get("id")
    lines.append(f"Primary category: **{cats[0]}** — this token vs the category's top by market cap "
                 f"(CoinGecko /coins/markets?category={slug}, {fetched}):")
    lines.append("")
    lines.append("| Token | Market cap | 24h volume | Vol/MCap | 7d change |")
    lines.append("|---|---|---|---|---|")
    shown = 0
    in_top = False
    for r in markets:
        if r.get("id") == tid:
            lines.append(row(r, bold=True))
            in_top = True
            shown += 1
        elif shown < 6:
            lines.append(row(r))
            shown += 1
    if not in_top:
        md = coin.get("market_data") or {}
        mc = (md.get("market_cap") or {}).get("usd")
        lines.append(f"- This token itself is **outside the category top 10** by market cap "
                     f"(its market cap: {fmt_usd(mc, 0)}, CoinGecko, {fetched}).")
    return lines


def _ordinal(n: float) -> str:
    n = int(n)
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def section_volatility(coin_id: str, flags: list[str]) -> list[str]:
    """Realized-volatility percentile from 90 days of CoinGecko price history."""
    import math
    import statistics

    lines = ["## Volatility check"]
    fetched = now_iso()
    try:
        chart = cg_get(f"/coins/{coin_id}/market_chart?vs_currency=usd&days=90")
        raw = chart.get("prices") or []
    except Exception:
        lines.append(f"- Volatility: CoinGecko market_chart unavailable/rate-limited this run ({fetched}).")
        return lines
    by_day: dict[int, float] = {}
    for ts, price in raw:
        if price:
            by_day[int(ts // 86_400_000)] = float(price)  # last sample of each UTC day
    prices = [by_day[d] for d in sorted(by_day)]
    if len(prices) < 30:
        lines.append(f"- Volatility: only {len(prices)} days of price history on CoinGecko "
                     f"({fetched}) — too short for a 90d volatility percentile.")
        return lines
    rets = [math.log(prices[i] / prices[i - 1]) for i in range(1, len(prices)) if prices[i - 1] > 0]
    vols = [statistics.pstdev(rets[i - 7:i]) * 100 for i in range(7, len(rets) + 1)]
    cur = vols[-1]
    pct = sum(1 for v in vols if v <= cur) / len(vols) * 100
    med = statistics.median(vols)
    lines.append(f"- 7d realized volatility (stdev of daily log returns): **{cur:.2f}%/day** — "
                 f"the **{_ordinal(pct)} percentile** of all 7d windows over the last {len(prices)} days "
                 f"(median {med:.2f}%/day; computed from CoinGecko /coins/{coin_id}/market_chart, {fetched})")
    if pct >= 90:
        flags.append(f"Volatility spike: current 7d realized volatility is at the {_ordinal(pct)} percentile of the last ~90 days.")
    return lines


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
    lines.append("")
    lines.extend(section_peers(coin, flags))
    lines.append("")
    lines.extend(section_volatility(coin_id, flags))
    platforms = coin.get("platforms") or {}
    sol_mint = platforms.get("solana")
    if sol_mint:
        lines.append("")
        lines.append("## DEX liquidity (Solana)")
        lines.extend(liquidity_lines(sol_mint, md.get("market_cap", {}).get("usd"), flags, fetched))
        lines.append("")
        lines.extend(section_onchain(sol_mint, flags, header="## On-chain checks (Solana)"))
    return "\n".join(lines), flags


def section_onchain(mint: str, flags: list[str], header: str = "## On-chain checks (Solana)") -> list[str]:
    lines = [header]
    fetched = now_iso()
    try:
        acct = rpc("getAccountInfo", [mint, {"encoding": "base64"}])
    except Exception as e:
        # RPC unreachable (proxy refusal, outage, ...) — report it in the
        # memo instead of failing the whole run, like every other source.
        lines.append(f"- On-chain checks unavailable this run: Solana public RPC could not be "
                     f"reached from this network ({e}, {fetched}) — mint/freeze authority and "
                     f"holder concentration were not verified.")
        flags.append("On-chain checks unavailable this run (Solana RPC unreachable) — re-run for mint/freeze authority and holder concentration.")
        return lines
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
    # DEX liquidity via GeckoTerminal pools (best effort) + liquidity/mcap ratio
    mcap = None
    if cg:
        mcap = (cg.get("market_data") or {}).get("market_cap", {}).get("usd")
    lines.extend(liquidity_lines(mint, mcap, flags, fetched))
    if cg:
        lines.append("")
        lines.extend(section_peers(cg, flags))
        if cg.get("id"):
            lines.append("")
            lines.extend(section_volatility(cg["id"], flags))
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
