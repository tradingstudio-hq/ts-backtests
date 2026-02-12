#!/usr/bin/env python3
"""
Piotroski F-Score Backtest via TradingStudio API

Annual rebalancing (April), equal weight, three portfolio tracks.
Fetches all data through the TradingStudio SQL API, caches in local DuckDB,
runs backtest locally. Any user with an API key can reproduce these results.

Signal: Piotroski F-Score computed from raw financial statements.
Universe: Bottom 20% by P/B, market cap > $100M.
Portfolios: Score 8-9 (long), Score 0-2 (avoid), All Value (baseline).
Benchmark: S&P 500 (SPY).

Usage:
    export TS_API_KEY="your_key_here"

    # Backtest US stocks (default)
    python3 piotroski/backtest.py

    # Backtest Indian stocks
    python3 piotroski/backtest.py --exchange BSE,NSE

    # Backtest with verbose output, save results
    python3 piotroski/backtest.py --verbose --output results.json

    # Backtest all exchanges
    python3 piotroski/backtest.py --global

Get your API key at: https://tradingstudio.finance/settings/api-keys
"""

import argparse
import duckdb
import json
import math
import os
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ts_client import TradingStudio

# --- Config ---
MKTCAP_MIN = 100_000_000  # $100M
PB_QUINTILE = 0.20  # Bottom 20% by P/B
RISK_FREE_RATE = 0.02

# Transaction costs by market cap tier
COST_LARGE = 0.001   # >$10B: 0.1%
COST_MID = 0.003     # $2-10B: 0.3%
COST_SMALL = 0.005   # $100M-2B: 0.5%

EXCHANGE_PRESETS = {
    "us": {"name": "US_MAJOR", "exchanges": ["NYSE", "NASDAQ", "AMEX"]},
    "india": {"name": "India", "exchanges": ["BSE", "NSE"]},
    "germany": {"name": "XETRA", "exchanges": ["XETRA"]},
    "china": {"name": "China", "exchanges": ["SHZ", "SHH"]},
    "hongkong": {"name": "HKSE", "exchanges": ["HKSE"]},
}


def generate_rebalance_dates():
    """Annual rebalance on April 1 (after annual reports filed)."""
    return [date(year, 4, 1) for year in range(1985, 2026)]


def fetch_data_via_api(ts, exchanges, verbose=False):
    """Fetch all historical financial data via TradingStudio API.

    Makes 7 SQL queries to pull:
    - Company profiles (for exchange filtering)
    - Income statements
    - Balance sheets
    - Cash flow statements
    - Key metrics (market cap)
    - Financial ratios (P/B)
    - EOD prices

    Returns a local DuckDB connection with all data cached in tables.
    """
    if exchanges:
        ex_filter = ", ".join(f"'{e}'" for e in exchanges)
        exchange_where_direct = f"WHERE exchange IN ({ex_filter})"
    else:
        exchange_where_direct = ""

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='4GB'")

    # 1. Get universe symbols from profile
    print("  Fetching exchange membership...")
    profile_sql = f"""
        SELECT DISTINCT symbol, exchange
        FROM profile
        {exchange_where_direct}
    """
    profiles = ts.query(profile_sql, verbose=verbose)
    if not profiles:
        print("  No symbols found for these exchanges.")
        return None

    symbols = [r["symbol"] for r in profiles]
    sym_values = ",".join(f"('{s}')" for s in symbols)
    print(f"  Universe: {len(symbols)} symbols")

    con.execute(f"CREATE TABLE universe(symbol VARCHAR); INSERT INTO universe VALUES {sym_values}")

    # Build symbol filter for SQL queries
    if exchanges:
        sym_filter_sql = f"""
            symbol IN (
                SELECT DISTINCT symbol FROM profile
                WHERE exchange IN ({ex_filter})
            )
        """
    else:
        sym_filter_sql = "1=1"

    # 2. Income statements
    print("  Fetching income statements...")
    inc_sql = f"""
        SELECT symbol, netIncome, grossProfit, revenue,
            CAST(date AS VARCHAR) as filing_date, period
        FROM income_statement
        WHERE period = 'FY'
            AND {sym_filter_sql}
    """
    inc_data = ts.query(inc_sql, verbose=verbose)
    print(f"    -> {len(inc_data)} rows")
    _load_into_duckdb(con, "income_cache", inc_data,
                      {"symbol": "VARCHAR", "netIncome": "DOUBLE", "grossProfit": "DOUBLE",
                       "revenue": "DOUBLE", "filing_date": "DATE", "period": "VARCHAR"})

    # 3. Balance sheets
    print("  Fetching balance sheets...")
    bal_sql = f"""
        SELECT symbol, totalAssets, totalCurrentAssets, totalCurrentLiabilities,
            longTermDebt, totalStockholdersEquity,
            CAST(date AS VARCHAR) as filing_date, period
        FROM balance_sheet
        WHERE period = 'FY'
            AND {sym_filter_sql}
    """
    bal_data = ts.query(bal_sql, verbose=verbose)
    print(f"    -> {len(bal_data)} rows")
    _load_into_duckdb(con, "balance_cache", bal_data,
                      {"symbol": "VARCHAR", "totalAssets": "DOUBLE", "totalCurrentAssets": "DOUBLE",
                       "totalCurrentLiabilities": "DOUBLE", "longTermDebt": "DOUBLE",
                       "totalStockholdersEquity": "DOUBLE", "filing_date": "DATE", "period": "VARCHAR"})

    # 4. Cash flow statements
    print("  Fetching cash flow statements...")
    cf_sql = f"""
        SELECT symbol, operatingCashFlow,
            CAST(date AS VARCHAR) as filing_date, period
        FROM cash_flow_statement
        WHERE period = 'FY'
            AND {sym_filter_sql}
    """
    cf_data = ts.query(cf_sql, verbose=verbose)
    print(f"    -> {len(cf_data)} rows")
    _load_into_duckdb(con, "cashflow_cache", cf_data,
                      {"symbol": "VARCHAR", "operatingCashFlow": "DOUBLE",
                       "filing_date": "DATE", "period": "VARCHAR"})

    # 5. Key metrics (market cap)
    print("  Fetching key metrics...")
    km_sql = f"""
        SELECT symbol, marketCap,
            CAST(date AS VARCHAR) as filing_date, period
        FROM key_metrics
        WHERE period = 'FY' AND marketCap IS NOT NULL
            AND {sym_filter_sql}
    """
    km_data = ts.query(km_sql, verbose=verbose)
    print(f"    -> {len(km_data)} rows")
    _load_into_duckdb(con, "metrics_cache", km_data,
                      {"symbol": "VARCHAR", "marketCap": "DOUBLE",
                       "filing_date": "DATE", "period": "VARCHAR"})

    # 6. Financial ratios (P/B)
    print("  Fetching financial ratios (P/B)...")
    fr_sql = f"""
        SELECT symbol, priceToBookRatio,
            CAST(date AS VARCHAR) as filing_date, period
        FROM financial_ratios
        WHERE period = 'FY' AND priceToBookRatio IS NOT NULL
            AND {sym_filter_sql}
    """
    fr_data = ts.query(fr_sql, verbose=verbose)
    print(f"    -> {len(fr_data)} rows")
    _load_into_duckdb(con, "ratios_cache", fr_data,
                      {"symbol": "VARCHAR", "priceToBookRatio": "DOUBLE",
                       "filing_date": "DATE", "period": "VARCHAR"})

    # 7. Prices (only for symbols with financial data + SPY)
    print("  Fetching prices...")
    syms_with_data = con.execute("""
        SELECT DISTINCT symbol FROM income_cache
        INTERSECT
        SELECT DISTINCT symbol FROM balance_cache
    """).fetchall()
    price_symbols = [r[0] for r in syms_with_data] + ["SPY"]
    print(f"    {len(price_symbols)} symbols have financial data")

    all_prices = []
    batch_size = 200
    for i in range(0, len(price_symbols), batch_size):
        batch = price_symbols[i:i + batch_size]
        sym_list = ", ".join(f"'{s}'" for s in batch)
        price_sql = f"""
            SELECT symbol, CAST(date AS VARCHAR) as trade_date, adjClose
            FROM historical_price_full
            WHERE symbol IN ({sym_list})
        """
        batch_prices = ts.query(price_sql, verbose=verbose)
        all_prices.extend(batch_prices)
        if verbose:
            print(f"    Batch {i // batch_size + 1}: {len(batch_prices)} price rows")

    print(f"    -> {len(all_prices)} total price rows")
    _load_into_duckdb(con, "prices_cache", all_prices,
                      {"symbol": "VARCHAR", "trade_date": "DATE", "adjClose": "DOUBLE"})
    con.execute("CREATE INDEX idx_prices_sym_date ON prices_cache(symbol, trade_date)")

    return con


def _load_into_duckdb(con, table_name, rows, schema):
    """Load a list of dicts into a DuckDB table."""
    if not rows:
        cols = ", ".join(f"{k} {v}" for k, v in schema.items())
        con.execute(f"CREATE TABLE {table_name}({cols})")
        return

    cols = list(schema.keys())
    col_defs = ", ".join(f"{k} {v}" for k, v in schema.items())
    con.execute(f"CREATE TABLE {table_name}({col_defs})")

    batch_size = 10000
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        values = []
        for row in batch:
            vals = []
            for c in cols:
                v = row.get(c)
                if v is None:
                    vals.append("NULL")
                elif schema[c] in ("VARCHAR", "DATE"):
                    vals.append(f"'{str(v).replace(chr(39), chr(39)+chr(39))}'")
                else:
                    vals.append(str(v))
            values.append(f"({','.join(vals)})")
        con.execute(f"INSERT INTO {table_name} VALUES {','.join(values)}")


def screen_and_score(con, target_date):
    """Compute Piotroski scores for value universe at a given rebalance date.

    Returns dict: {symbol: (score, market_cap)}
    """
    cutoff = target_date - timedelta(days=45)
    prev_year_cutoff = cutoff - timedelta(days=400)

    rows = con.execute("""
        WITH
        inc_curr AS (
            SELECT symbol, netIncome, grossProfit, revenue, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM income_cache WHERE filing_date <= ? AND filing_date > ?
        ),
        inc_prev AS (
            SELECT symbol, netIncome, grossProfit, revenue, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM income_cache WHERE filing_date <= ?
        ),
        bal_curr AS (
            SELECT symbol, totalAssets, totalCurrentAssets, totalCurrentLiabilities,
                longTermDebt, totalStockholdersEquity, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM balance_cache WHERE filing_date <= ? AND filing_date > ?
        ),
        bal_prev AS (
            SELECT symbol, totalAssets, longTermDebt, totalCurrentAssets, totalCurrentLiabilities,
                totalStockholdersEquity, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM balance_cache WHERE filing_date <= ?
        ),
        cf_curr AS (
            SELECT symbol, operatingCashFlow, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM cashflow_cache WHERE filing_date <= ? AND filing_date > ?
        ),
        met AS (
            SELECT symbol, marketCap, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM metrics_cache WHERE filing_date <= ?
        ),
        rat AS (
            SELECT symbol, priceToBookRatio, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM ratios_cache WHERE filing_date <= ?
        ),
        -- Value universe: bottom P/B quintile, market cap > $100M
        pb_universe AS (
            SELECT rat.symbol, rat.priceToBookRatio, met.marketCap,
                PERCENT_RANK() OVER (ORDER BY rat.priceToBookRatio ASC) AS pb_pctile
            FROM rat
            JOIN met ON rat.symbol = met.symbol AND met.rn = 1
            WHERE rat.rn = 1
              AND rat.priceToBookRatio > 0
              AND met.marketCap > ?
        ),
        value_stocks AS (
            SELECT symbol, priceToBookRatio, marketCap
            FROM pb_universe
            WHERE pb_pctile <= ?
        ),
        -- Compute Piotroski F-Score (9 signals)
        scored AS (
            SELECT ic.symbol,
                -- Profitability (4)
                CASE WHEN ic.netIncome > 0 THEN 1 ELSE 0 END AS f1_ni,
                CASE WHEN cf.operatingCashFlow > 0 THEN 1 ELSE 0 END AS f2_ocf,
                CASE WHEN bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (ic.netIncome / bc.totalAssets) > (ip.netIncome / bp.totalAssets) THEN 1 ELSE 0 END AS f3_roa,
                CASE WHEN cf.operatingCashFlow > ic.netIncome THEN 1 ELSE 0 END AS f4_accrual,
                -- Leverage/Liquidity (3)
                CASE WHEN bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (COALESCE(bc.longTermDebt,0) / bc.totalAssets) < (COALESCE(bp.longTermDebt,0) / bp.totalAssets) THEN 1 ELSE 0 END AS f5_leverage,
                CASE WHEN bc.totalCurrentAssets > 0 AND bc.totalCurrentLiabilities > 0
                     AND bp.totalCurrentAssets > 0 AND bp.totalCurrentLiabilities > 0
                     AND (bc.totalCurrentAssets / bc.totalCurrentLiabilities) > (bp.totalCurrentAssets / bp.totalCurrentLiabilities) THEN 1 ELSE 0 END AS f6_liquidity,
                CASE WHEN bc.totalStockholdersEquity >= bp.totalStockholdersEquity THEN 1 ELSE 0 END AS f7_no_dilution,
                -- Efficiency (2)
                CASE WHEN ic.revenue > 0 AND ip.revenue > 0 AND bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (ic.revenue / bc.totalAssets) > (ip.revenue / bp.totalAssets) THEN 1 ELSE 0 END AS f8_turnover,
                CASE WHEN ic.grossProfit > 0 AND ip.grossProfit > 0 AND ic.revenue > 0 AND ip.revenue > 0
                     AND (ic.grossProfit / ic.revenue) > (ip.grossProfit / ip.revenue) THEN 1 ELSE 0 END AS f9_margin,
                vs.marketCap
            FROM value_stocks vs
            JOIN inc_curr ic ON vs.symbol = ic.symbol AND ic.rn = 1
            JOIN inc_prev ip ON vs.symbol = ip.symbol AND ip.rn = 1
            JOIN bal_curr bc ON vs.symbol = bc.symbol AND bc.rn = 1
            JOIN bal_prev bp ON vs.symbol = bp.symbol AND bp.rn = 1
            JOIN cf_curr cf ON vs.symbol = cf.symbol AND cf.rn = 1
        )
        SELECT symbol,
            (f1_ni + f2_ocf + f3_roa + f4_accrual + f5_leverage + f6_liquidity
             + f7_no_dilution + f8_turnover + f9_margin) AS f_score,
            marketCap
        FROM scored
    """, [
        cutoff, prev_year_cutoff,       # inc_curr
        prev_year_cutoff,               # inc_prev
        cutoff, prev_year_cutoff,       # bal_curr
        prev_year_cutoff,               # bal_prev
        cutoff, prev_year_cutoff,       # cf_curr
        cutoff,                         # met
        cutoff,                         # rat
        MKTCAP_MIN,                     # market cap filter
        PB_QUINTILE,                    # P/B quintile
    ]).fetchall()

    return {r[0]: (r[1], r[2]) for r in rows}


def get_price(con, symbol, target_date):
    """Get adjusted close price on or just after target_date."""
    end = target_date + timedelta(days=10)
    row = con.execute("""
        SELECT adjClose FROM prices_cache
        WHERE symbol = ? AND trade_date >= ? AND trade_date <= ?
        ORDER BY trade_date ASC LIMIT 1
    """, [symbol, target_date.isoformat(), end.isoformat()]).fetchone()
    return row[0] if row else None


def transaction_cost(market_cap):
    """Size-tiered transaction cost."""
    if market_cap and market_cap > 10_000_000_000:
        return COST_LARGE
    elif market_cap and market_cap > 2_000_000_000:
        return COST_MID
    return COST_SMALL


def run_backtest(con, verbose=False):
    """Run the full Piotroski backtest with three portfolio tracks."""
    print("Phase 2: Running annual backtest (1985-2025)...")
    dates = generate_rebalance_dates()
    periods = []

    for i in range(len(dates) - 1):
        entry_date = dates[i]
        exit_date = dates[i + 1]

        scored = screen_and_score(con, entry_date)
        if not scored:
            if verbose:
                print(f"  {entry_date.year}: No scored stocks found, skipping")
            continue

        # Split into portfolio groups
        high = {s: v for s, v in scored.items() if v[0] >= 8}
        low = {s: v for s, v in scored.items() if v[0] <= 2}

        # Compute equal-weight returns for each group
        track_returns = {}
        for name, portfolio in [("high", high), ("low", low), ("all", scored)]:
            returns = []
            for sym, (score, mcap) in portfolio.items():
                ep = get_price(con, sym, entry_date)
                xp = get_price(con, sym, exit_date)
                if ep and xp and ep > 0:
                    raw_ret = (xp - ep) / ep
                    cost = transaction_cost(mcap)
                    net_ret = raw_ret - (2 * cost)  # Buy + sell
                    returns.append(net_ret)
            track_returns[name] = sum(returns) / len(returns) if returns else 0.0

        # SPY benchmark
        spy_ep = get_price(con, "SPY", entry_date)
        spy_xp = get_price(con, "SPY", exit_date)
        spy_ret = (spy_xp - spy_ep) / spy_ep if spy_ep and spy_xp and spy_ep > 0 else None

        periods.append({
            "year": entry_date.year,
            "entry": entry_date.isoformat(),
            "exit": exit_date.isoformat(),
            "high_return": track_returns["high"],
            "low_return": track_returns["low"],
            "all_return": track_returns["all"],
            "spy_return": spy_ret,
            "high_count": len(high),
            "low_count": len(low),
            "all_count": len(scored),
        })

        if verbose:
            h_pct = track_returns["high"] * 100
            l_pct = track_returns["low"] * 100
            s_pct = spy_ret * 100 if spy_ret else 0
            print(f"  {entry_date.year}: Score 8-9={h_pct:+.1f}% ({len(high)}), "
                  f"Score 0-2={l_pct:+.1f}% ({len(low)}), "
                  f"All={track_returns['all']*100:+.1f}% ({len(scored)}), "
                  f"SPY={s_pct:+.1f}%")

    print(f"Phase 2 complete: {len(periods)} annual periods.\n")
    return periods


def compute_metrics(periods, universe_name):
    """Compute summary statistics for all three portfolio tracks."""
    valid = [p for p in periods if p["spy_return"] is not None]
    n = len(valid)
    if n == 0:
        return {"universe": universe_name, "error": "No valid periods"}

    results = {}
    for track in ["high", "low", "all", "spy"]:
        key = f"{track}_return" if track != "spy" else "spy_return"
        rets = [p[key] for p in valid]

        cumulative = 1.0
        peak = 1.0
        max_dd = 0.0
        neg_years = 0
        for r in rets:
            cumulative *= (1 + r)
            if cumulative > peak:
                peak = cumulative
            dd = (cumulative - peak) / peak
            if dd < max_dd:
                max_dd = dd
            if r < 0:
                neg_years += 1

        cagr = (cumulative ** (1.0 / n)) - 1 if n > 0 else 0

        mean_r = sum(rets) / n
        var_r = sum((r - mean_r) ** 2 for r in rets) / (n - 1) if n > 1 else 0
        vol = math.sqrt(var_r)

        sharpe = (cagr - RISK_FREE_RATE) / vol if vol > 0 else 0

        results[track] = {
            "cagr": round(cagr * 100, 2),
            "total_return": round((cumulative - 1) * 100, 2),
            "volatility": round(vol * 100, 2),
            "sharpe": round(sharpe, 3),
            "max_drawdown": round(max_dd * 100, 1),
            "pct_negative_years": round(neg_years / n * 100, 0),
        }

    # Decade breakdown
    decades = {}
    for p in valid:
        yr = p["year"]
        if yr < 1990:
            d = "1985-89"
        elif yr < 2000:
            d = "1990s"
        elif yr < 2010:
            d = "2000s"
        elif yr < 2020:
            d = "2010s"
        else:
            d = "2020-25"

        if d not in decades:
            decades[d] = {"high": [], "low": [], "all": []}
        decades[d]["high"].append(p["high_return"])
        decades[d]["low"].append(p["low_return"])
        decades[d]["all"].append(p["all_return"])

    decade_results = []
    for d in ["1985-89", "1990s", "2000s", "2010s", "2020-25"]:
        if d in decades:
            h_avg = sum(decades[d]["high"]) / len(decades[d]["high"]) * 100
            l_avg = sum(decades[d]["low"]) / len(decades[d]["low"]) * 100
            decade_results.append({
                "decade": d,
                "high_return": round(h_avg, 1),
                "low_return": round(l_avg, 1),
                "spread": round(h_avg - l_avg, 1),
            })

    # Alpha decomposition
    high_alpha = results["high"]["cagr"] - results["all"]["cagr"]
    avoid_alpha = results["all"]["cagr"] - results["low"]["cagr"]

    # Pre/post publication
    pre = [p for p in valid if p["year"] < 2000]
    post = [p for p in valid if p["year"] >= 2000]
    pre_spread = None
    post_spread = None
    if pre:
        pre_h = sum(p["high_return"] for p in pre) / len(pre) * 100
        pre_l = sum(p["low_return"] for p in pre) / len(pre) * 100
        pre_spread = round(pre_h - pre_l, 1)
    if post:
        post_h = sum(p["high_return"] for p in post) / len(post) * 100
        post_l = sum(p["low_return"] for p in post) / len(post) * 100
        post_spread = round(post_h - post_l, 1)

    return {
        "universe": universe_name,
        "period": f"1985-2025 ({n} years)",
        "rebalancing": "annual (April 1)",
        "weighting": "equal weight",
        "transaction_costs": "0.1-0.5% per trade (size-tiered)",
        "portfolios": {
            "score_8_9": results["high"],
            "score_0_2": results["low"],
            "all_value": results["all"],
            "sp500": results["spy"],
        },
        "spread_cagr": round(results["high"]["cagr"] - results["low"]["cagr"], 2),
        "alpha_decomposition": {
            "selection_alpha": round(high_alpha, 1),
            "avoidance_alpha": round(avoid_alpha, 1),
        },
        "decade_breakdown": decade_results,
        "publication_effect": {
            "pre_2000_spread": pre_spread,
            "post_2000_spread": post_spread,
        },
    }


def print_summary(m):
    p = m["portfolios"]
    print("\n" + "=" * 75)
    print(f"PIOTROSKI F-SCORE BACKTEST: {m['universe']}")
    print("=" * 75)
    print(f"Period: {m['period']}")
    print(f"Rebalancing: {m['rebalancing']}")
    print(f"Costs: {m['transaction_costs']}")
    print("-" * 75)

    print(f"{'Portfolio':<20} {'CAGR':>8} {'Vol':>8} {'Sharpe':>8} {'MaxDD':>8} {'%Neg':>6}")
    print("-" * 75)
    for name, label in [("score_8_9", "Score 8-9"), ("all_value", "All Value"),
                         ("score_0_2", "Score 0-2"), ("sp500", "S&P 500")]:
        d = p[name]
        print(f"{label:<20} {d['cagr']:>7.1f}% {d['volatility']:>7.1f}% "
              f"{d['sharpe']:>8.3f} {d['max_drawdown']:>7.1f}% {d['pct_negative_years']:>5.0f}%")

    print(f"\nSpread (8-9 minus 0-2): {m['spread_cagr']:.1f}% per year")
    print(f"Selection alpha (8-9 vs all): +{m['alpha_decomposition']['selection_alpha']:.1f}%")
    print(f"Avoidance alpha (all vs 0-2): +{m['alpha_decomposition']['avoidance_alpha']:.1f}%")

    if m.get("decade_breakdown"):
        print(f"\n{'Decade':<12} {'Score 8-9':>10} {'Score 0-2':>10} {'Spread':>10}")
        print("-" * 45)
        for d in m["decade_breakdown"]:
            print(f"{d['decade']:<12} {d['high_return']:>9.1f}% {d['low_return']:>9.1f}% {d['spread']:>+9.1f}%")

    pub = m.get("publication_effect", {})
    if pub.get("pre_2000_spread") and pub.get("post_2000_spread"):
        print(f"\nPre-publication (1985-1999): {pub['pre_2000_spread']:.1f}% spread")
        print(f"Post-publication (2000-2025): {pub['post_2000_spread']:.1f}% spread")

    print("=" * 75)
    print("\nData: TradingStudio (tradingstudio.finance)")


def main():
    parser = argparse.ArgumentParser(description="Piotroski F-Score backtest via TradingStudio API")
    parser.add_argument("--exchange", type=str, help="Exchange(s), comma-separated")
    parser.add_argument("--preset", type=str, choices=EXCHANGE_PRESETS.keys(),
                        help="Use a preset exchange group")
    parser.add_argument("--global", dest="global_bt", action="store_true",
                        help="Backtest all exchanges (no filter)")
    parser.add_argument("--api-key", type=str, help="API key (or set TS_API_KEY env var)")
    parser.add_argument("--base-url", type=str, help="API base URL")
    parser.add_argument("--output", type=str, help="Output JSON file for results")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    args = parser.parse_args()

    # Determine exchanges
    if args.global_bt:
        exchanges = None
        universe_name = "Global"
    elif args.preset:
        preset = EXCHANGE_PRESETS[args.preset]
        exchanges = preset["exchanges"]
        universe_name = preset["name"]
    elif args.exchange:
        exchanges = [e.strip().upper() for e in args.exchange.split(",")]
        universe_name = "_".join(exchanges) if len(exchanges) > 1 else exchanges[0]
    else:
        exchanges = ["NYSE", "NASDAQ", "AMEX"]
        universe_name = "US Value (bottom 20% P/B, >$100M)"

    print("=" * 75)
    print("PIOTROSKI F-SCORE BACKTEST via TradingStudio API")
    print(f"Universe: {universe_name}" + (f" ({', '.join(exchanges)})" if exchanges else ""))
    print(f"Signal: Bottom {int(PB_QUINTILE*100)}% P/B, MCap > ${MKTCAP_MIN//1_000_000}M")
    print(f"Portfolios: Score 8-9 (long), Score 0-2 (avoid), All Value (baseline)")
    print(f"Rebalancing: Annual (April 1), 1985-2025")
    print("=" * 75)

    ts = TradingStudio(api_key=args.api_key, base_url=args.base_url)

    # Phase 1: Fetch data
    print("\nPhase 1: Fetching data via API...")
    t0 = time.time()
    con = fetch_data_via_api(ts, exchanges, verbose=args.verbose)
    if con is None:
        print("No data available. Exiting.")
        sys.exit(1)
    fetch_time = time.time() - t0
    print(f"\nData fetched in {fetch_time:.0f}s")

    # Phase 2: Run backtest locally
    t1 = time.time()
    periods = run_backtest(con, verbose=args.verbose)
    bt_time = time.time() - t1

    # Phase 3: Compute and display metrics
    metrics = compute_metrics(periods, universe_name)
    print_summary(metrics)

    total_time = time.time() - t0
    print(f"\nTotal time: {total_time:.0f}s (fetch: {fetch_time:.0f}s, backtest: {bt_time:.0f}s)")

    # Save results
    if args.output:
        with open(args.output, "w") as f:
            json.dump(metrics, f, indent=2)
        print(f"Results saved to {args.output}")

    con.close()


if __name__ == "__main__":
    main()
