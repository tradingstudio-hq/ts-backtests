#!/usr/bin/env python3
"""
QARP Multi-Exchange Backtest via TradingStudio API

Same 7-factor QARP signal as the original backtest, but fetches all data
through the TradingStudio SQL API. Any user with an API key can reproduce
these results.

Signal: Piotroski >= 7, ROE > 15%, D/E < 0.5, CR > 1.5, IQ > 1.0, P/E 5-25, MCap > $1B
Portfolio: Equal weight all qualifying. Cash if < 10 qualify.
Rebalancing: Semi-annual (Jan/Jul), 2000-2025.

Usage:
    export TS_API_KEY="your_key_here"

    # Backtest US stocks (default)
    python3 qarp/backtest.py

    # Backtest Indian stocks
    python3 qarp/backtest.py --exchange BSE,NSE

    # Backtest German stocks
    python3 qarp/backtest.py --exchange XETRA

    # Backtest all exchanges
    python3 qarp/backtest.py --global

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

# --- Signal parameters ---
PIOTROSKI_MIN = 7
ROE_MIN = 0.15
DE_MAX = 0.5
PE_MIN = 5
PE_MAX = 25
CR_MIN = 1.5
IQ_MIN = 1.0
MKTCAP_MIN = 1_000_000_000
MIN_STOCKS = 10
RISK_FREE_RATE = 0.02

EXCHANGE_PRESETS = {
    "us": {"name": "US_MAJOR", "exchanges": ["NYSE", "NASDAQ", "AMEX"]},
    "india": {"name": "India", "exchanges": ["BSE", "NSE"]},
    "germany": {"name": "XETRA", "exchanges": ["XETRA"]},
    "china": {"name": "China", "exchanges": ["SHZ", "SHH"]},
    "hongkong": {"name": "HKSE", "exchanges": ["HKSE"]},
}


def generate_rebalance_dates():
    dates = []
    for year in range(2000, 2026):
        for month in [1, 7]:
            d = date(year, month, 1)
            if d <= date(2025, 1, 1):
                dates.append(d)
    return dates


def fetch_data_via_api(ts, exchanges, verbose=False):
    """Fetch all historical financial data via TradingStudio API.

    Makes 7 SQL queries to pull:
    - Company profiles (for exchange filtering)
    - Key metrics (ROE, market cap)
    - Financial ratios (P/E, D/E)
    - Income statements (for Piotroski)
    - Balance sheets (for Piotroski)
    - Cash flow statements (for Piotroski)
    - EOD prices (for return calculation)

    Returns a local DuckDB connection with all data cached in tables.
    """
    if exchanges:
        ex_filter = ", ".join(f"'{e}'" for e in exchanges)
        exchange_where = f"AND p.exchange IN ({ex_filter})"
        exchange_where_direct = f"WHERE exchange IN ({ex_filter})"
    else:
        exchange_where = ""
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
    # For large universes, use exchange filter instead of symbol list
    if exchanges:
        sym_filter_sql = f"""
            symbol IN (
                SELECT DISTINCT symbol FROM profile
                WHERE exchange IN ({ex_filter})
            )
        """
    else:
        sym_filter_sql = "1=1"  # no filter

    # 2. Key metrics (historical)
    print("  Fetching key metrics...")
    km_sql = f"""
        SELECT symbol, returnOnEquity, marketCap,
            CAST(date AS VARCHAR) as filing_date, period
        FROM key_metrics
        WHERE period = 'FY' AND returnOnEquity IS NOT NULL
            AND {sym_filter_sql}
    """
    km_data = ts.query(km_sql, verbose=verbose)
    print(f"    -> {len(km_data)} rows")
    _load_into_duckdb(con, "metrics_cache", km_data,
                      {"symbol": "VARCHAR", "returnOnEquity": "DOUBLE", "marketCap": "DOUBLE",
                       "filing_date": "DATE", "period": "VARCHAR"})

    # 3. Financial ratios (historical)
    print("  Fetching financial ratios...")
    fr_sql = f"""
        SELECT symbol, priceToEarningsRatio, debtToEquityRatio,
            CAST(date AS VARCHAR) as filing_date, period
        FROM financial_ratios
        WHERE period = 'FY' AND priceToEarningsRatio IS NOT NULL
            AND {sym_filter_sql}
    """
    fr_data = ts.query(fr_sql, verbose=verbose)
    print(f"    -> {len(fr_data)} rows")
    _load_into_duckdb(con, "ratios_cache", fr_data,
                      {"symbol": "VARCHAR", "priceToEarningsRatio": "DOUBLE",
                       "debtToEquityRatio": "DOUBLE", "filing_date": "DATE", "period": "VARCHAR"})

    # 4. Income statements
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

    # 5. Balance sheets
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

    # 6. Cash flow statements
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

    # 7. Prices (only for symbols with financial data + SPY)
    print("  Fetching prices...")
    # Get symbols that have financial data
    syms_with_data = con.execute("""
        SELECT DISTINCT symbol FROM income_cache
        INTERSECT
        SELECT DISTINCT symbol FROM balance_cache
    """).fetchall()
    price_symbols = [r[0] for r in syms_with_data] + ["SPY"]
    print(f"    {len(price_symbols)} symbols have financial data")

    # Fetch prices in batches (API may have row limits)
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
        # Create empty table
        cols = ", ".join(f"{k} {v}" for k, v in schema.items())
        con.execute(f"CREATE TABLE {table_name}({cols})")
        return

    cols = list(schema.keys())
    col_defs = ", ".join(f"{k} {v}" for k, v in schema.items())
    con.execute(f"CREATE TABLE {table_name}({col_defs})")

    # Insert in batches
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


def screen_stocks(con, target_date):
    """Screen for QARP using cached data. Same logic as original backtest."""
    cutoff = target_date - timedelta(days=45)
    prev_year_cutoff = cutoff - timedelta(days=400)

    rows = con.execute("""
        WITH inc_curr AS (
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
        m AS (
            SELECT symbol, returnOnEquity, marketCap, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM metrics_cache WHERE filing_date <= ?
        ),
        r AS (
            SELECT symbol, priceToEarningsRatio, debtToEquityRatio, filing_date,
                ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY filing_date DESC) AS rn
            FROM ratios_cache WHERE filing_date <= ?
        ),
        piotroski AS (
            SELECT ic.symbol,
                CASE WHEN ic.netIncome > 0 THEN 1 ELSE 0 END AS f1_ni,
                CASE WHEN cf.operatingCashFlow > 0 THEN 1 ELSE 0 END AS f2_ocf,
                CASE WHEN bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (ic.netIncome / bc.totalAssets) > (ip.netIncome / bp.totalAssets) THEN 1 ELSE 0 END AS f3_roa,
                CASE WHEN cf.operatingCashFlow > ic.netIncome THEN 1 ELSE 0 END AS f4_accrual,
                CASE WHEN bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (COALESCE(bc.longTermDebt,0) / bc.totalAssets) < (COALESCE(bp.longTermDebt,0) / bp.totalAssets) THEN 1 ELSE 0 END AS f5_leverage,
                CASE WHEN bc.totalCurrentAssets > 0 AND bc.totalCurrentLiabilities > 0
                     AND bp.totalCurrentAssets > 0 AND bp.totalCurrentLiabilities > 0
                     AND (bc.totalCurrentAssets / bc.totalCurrentLiabilities) > (bp.totalCurrentAssets / bp.totalCurrentLiabilities) THEN 1 ELSE 0 END AS f6_liquidity,
                CASE WHEN bc.totalStockholdersEquity >= bp.totalStockholdersEquity THEN 1 ELSE 0 END AS f7_no_dilution,
                CASE WHEN ic.revenue > 0 AND ip.revenue > 0 AND bc.totalAssets > 0 AND bp.totalAssets > 0
                     AND (ic.revenue / bc.totalAssets) > (ip.revenue / bp.totalAssets) THEN 1 ELSE 0 END AS f8_turnover,
                CASE WHEN ic.grossProfit > 0 AND ip.grossProfit > 0 AND ic.revenue > 0 AND ip.revenue > 0
                     AND (ic.grossProfit / ic.revenue) > (ip.grossProfit / ip.revenue) THEN 1 ELSE 0 END AS f9_margin,
                CASE WHEN bc.totalCurrentLiabilities > 0
                     THEN bc.totalCurrentAssets * 1.0 / bc.totalCurrentLiabilities
                     ELSE NULL END AS current_ratio,
                CASE WHEN ic.netIncome > 0
                     THEN cf.operatingCashFlow * 1.0 / ic.netIncome
                     ELSE NULL END AS income_quality
            FROM inc_curr ic
            JOIN inc_prev ip ON ic.symbol = ip.symbol AND ip.rn = 1
            JOIN bal_curr bc ON ic.symbol = bc.symbol AND bc.rn = 1
            JOIN bal_prev bp ON ic.symbol = bp.symbol AND bp.rn = 1
            JOIN cf_curr cf ON ic.symbol = cf.symbol AND cf.rn = 1
            WHERE ic.rn = 1
        ),
        scored AS (
            SELECT symbol,
                (f1_ni + f2_ocf + f3_roa + f4_accrual + f5_leverage + f6_liquidity
                 + f7_no_dilution + f8_turnover + f9_margin) AS f_score,
                current_ratio,
                income_quality
            FROM piotroski
        )
        SELECT s.symbol
        FROM scored s
        JOIN m ON s.symbol = m.symbol AND m.rn = 1
        JOIN r ON s.symbol = r.symbol AND r.rn = 1
        WHERE s.f_score >= ?
          AND m.returnOnEquity > ?
          AND r.debtToEquityRatio >= 0
          AND r.debtToEquityRatio < ?
          AND s.current_ratio IS NOT NULL
          AND s.current_ratio > ?
          AND s.income_quality IS NOT NULL
          AND s.income_quality > ?
          AND r.priceToEarningsRatio > ?
          AND r.priceToEarningsRatio < ?
          AND m.marketCap > ?
        ORDER BY s.f_score DESC, m.returnOnEquity DESC
    """, [cutoff, prev_year_cutoff,
          prev_year_cutoff,
          cutoff, prev_year_cutoff,
          prev_year_cutoff,
          cutoff, prev_year_cutoff,
          cutoff,
          cutoff,
          PIOTROSKI_MIN, ROE_MIN, DE_MAX, CR_MIN, IQ_MIN,
          PE_MIN, PE_MAX, MKTCAP_MIN]).fetchall()
    return [r[0] for r in rows]


def get_prices(con, symbols, target_date):
    if not symbols:
        return {}
    end_date = target_date + timedelta(days=10)
    sym_list = ",".join(f"'{s}'" for s in symbols)
    rows = con.execute(f"""
        SELECT symbol, trade_date, adjClose
        FROM prices_cache
        WHERE symbol IN ({sym_list})
          AND trade_date >= '{target_date.isoformat()}'
          AND trade_date <= '{end_date.isoformat()}'
        QUALIFY ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date ASC) = 1
    """).fetchall()
    return {r[0]: r[2] for r in rows}


def run_backtest(con, verbose=False):
    rebalance_dates = generate_rebalance_dates()
    results = []

    for i in range(len(rebalance_dates) - 1):
        entry_date = rebalance_dates[i]
        exit_date = rebalance_dates[i + 1]

        portfolio = screen_stocks(con, entry_date)

        if len(portfolio) < MIN_STOCKS:
            spy_entry = get_prices(con, ["SPY"], entry_date)
            spy_exit = get_prices(con, ["SPY"], exit_date)
            spy_return = None
            if "SPY" in spy_entry and "SPY" in spy_exit and spy_entry["SPY"] > 0:
                spy_return = (spy_exit["SPY"] - spy_entry["SPY"]) / spy_entry["SPY"]

            results.append({
                "rebalance_date": entry_date.isoformat(),
                "exit_date": exit_date.isoformat(),
                "portfolio_return": 0.0,
                "spy_return": round(spy_return, 6) if spy_return is not None else None,
                "stocks_held": 0,
                "holdings": f"CASH ({len(portfolio)} passed)",
            })
            if verbose:
                print(f"    {entry_date}: {len(portfolio)} passed (< {MIN_STOCKS}), CASH")
            continue

        entry_prices = get_prices(con, portfolio, entry_date)
        exit_prices = get_prices(con, portfolio, exit_date)

        returns = []
        for sym in portfolio:
            ep = entry_prices.get(sym)
            xp = exit_prices.get(sym)
            if ep and xp and ep > 0:
                returns.append((xp - ep) / ep)

        port_return = sum(returns) / len(returns) if returns else 0.0

        spy_entry = get_prices(con, ["SPY"], entry_date)
        spy_exit = get_prices(con, ["SPY"], exit_date)
        spy_return = None
        if "SPY" in spy_entry and "SPY" in spy_exit and spy_entry["SPY"] > 0:
            spy_return = (spy_exit["SPY"] - spy_entry["SPY"]) / spy_entry["SPY"]

        results.append({
            "rebalance_date": entry_date.isoformat(),
            "exit_date": exit_date.isoformat(),
            "portfolio_return": round(port_return, 6),
            "spy_return": round(spy_return, 6) if spy_return is not None else None,
            "stocks_held": len(returns),
            "holdings": ",".join(portfolio),
        })

        if verbose:
            excess = ""
            if spy_return is not None:
                excess = f"  ex={((port_return - spy_return) * 100):+.1f}%"
            print(f"    {entry_date}: {len(returns)} stocks, "
                  f"port={port_return * 100:.1f}%, spy={spy_return * 100 if spy_return else 0:.1f}%{excess}")

    return results


def compute_metrics(results, universe_name):
    valid = [r for r in results if r["portfolio_return"] is not None and r["spy_return"] is not None]
    if not valid:
        return {"universe": universe_name, "error": "No valid periods"}

    port_returns = [r["portfolio_return"] for r in valid]
    spy_returns = [r["spy_return"] for r in valid]
    n_periods = len(valid)

    port_cumulative = 1.0
    spy_cumulative = 1.0
    port_peak = 1.0
    port_max_dd = 0.0
    spy_peak = 1.0
    spy_max_dd = 0.0

    for pr, sr in zip(port_returns, spy_returns):
        port_cumulative *= (1 + pr)
        spy_cumulative *= (1 + sr)
        if port_cumulative > port_peak:
            port_peak = port_cumulative
        dd = (port_cumulative - port_peak) / port_peak
        if dd < port_max_dd:
            port_max_dd = dd
        if spy_cumulative > spy_peak:
            spy_peak = spy_cumulative
        dd_spy = (spy_cumulative - spy_peak) / spy_peak
        if dd_spy < spy_max_dd:
            spy_max_dd = dd_spy

    years = n_periods / 2.0
    port_cagr = (port_cumulative ** (1 / years)) - 1 if years > 0 else 0
    spy_cagr = (spy_cumulative ** (1 / years)) - 1 if years > 0 else 0

    port_mean = sum(port_returns) / n_periods
    port_var = sum((r - port_mean) ** 2 for r in port_returns) / (n_periods - 1) if n_periods > 1 else 0
    port_vol = math.sqrt(port_var) * math.sqrt(2)  # annualize semi-annual

    spy_mean = sum(spy_returns) / n_periods
    spy_var = sum((r - spy_mean) ** 2 for r in spy_returns) / (n_periods - 1) if n_periods > 1 else 0
    spy_vol = math.sqrt(spy_var) * math.sqrt(2)

    port_sharpe = (port_cagr - RISK_FREE_RATE) / port_vol if port_vol > 0 else 0
    spy_sharpe = (spy_cagr - RISK_FREE_RATE) / spy_vol if spy_vol > 0 else 0

    wins = sum(1 for pr, sr in zip(port_returns, spy_returns) if pr > sr)
    win_rate = wins / n_periods

    cash_periods = sum(1 for r in results if r["stocks_held"] == 0)
    invested = [r["stocks_held"] for r in results if r["stocks_held"] > 0]
    avg_stocks = sum(invested) / len(invested) if invested else 0

    # Annual returns
    annual = {}
    for r in valid:
        year = r["rebalance_date"][:4]
        if year not in annual:
            annual[year] = {"port": 1.0, "spy": 1.0, "n": 0}
        annual[year]["port"] *= (1 + r["portfolio_return"])
        annual[year]["spy"] *= (1 + r["spy_return"])
        annual[year]["n"] += 1

    annual_returns = []
    for year in sorted(annual.keys()):
        d = annual[year]
        if d["n"] >= 2:
            pr = d["port"] - 1
            sr = d["spy"] - 1
            annual_returns.append({
                "year": int(year),
                "portfolio": round(pr * 100, 2),
                "spy": round(sr * 100, 2),
                "excess": round((pr - sr) * 100, 2),
            })

    return {
        "universe": universe_name,
        "n_periods": n_periods,
        "years": round(years, 1),
        "cash_periods": cash_periods,
        "invested_periods": n_periods - cash_periods,
        "avg_stocks_when_invested": round(avg_stocks, 1),
        "portfolio": {
            "total_return": round((port_cumulative - 1) * 100, 2),
            "cagr": round(port_cagr * 100, 2),
            "max_drawdown": round(port_max_dd * 100, 2),
            "annualized_volatility": round(port_vol * 100, 2),
            "sharpe_ratio": round(port_sharpe, 3),
        },
        "spy": {
            "total_return": round((spy_cumulative - 1) * 100, 2),
            "cagr": round(spy_cagr * 100, 2),
            "max_drawdown": round(spy_max_dd * 100, 2),
            "annualized_volatility": round(spy_vol * 100, 2),
            "sharpe_ratio": round(spy_sharpe, 3),
        },
        "excess_cagr": round((port_cagr - spy_cagr) * 100, 2),
        "win_rate_vs_spy": round(win_rate * 100, 1),
        "annual_returns": annual_returns,
    }


def print_results(metrics):
    """Print formatted backtest results."""
    print("\n" + "=" * 60)
    print(f"RESULTS: {metrics['universe']}")
    print("=" * 60)

    p = metrics["portfolio"]
    s = metrics["spy"]

    print(f"\n{'Metric':<30} {'QARP':>12} {'S&P 500':>12}")
    print("-" * 56)
    print(f"{'CAGR':<30} {p['cagr']:>11.2f}% {s['cagr']:>11.2f}%")
    print(f"{'Total Return':<30} {p['total_return']:>10.1f}% {s['total_return']:>10.1f}%")
    print(f"{'Max Drawdown':<30} {p['max_drawdown']:>11.2f}% {s['max_drawdown']:>11.2f}%")
    print(f"{'Volatility':<30} {p['annualized_volatility']:>11.2f}% {s['annualized_volatility']:>11.2f}%")
    print(f"{'Sharpe Ratio':<30} {p['sharpe_ratio']:>12.3f} {s['sharpe_ratio']:>12.3f}")
    print(f"\n{'Excess CAGR':<30} {metrics['excess_cagr']:>11.2f}%")
    print(f"{'Win Rate vs SPY':<30} {metrics['win_rate_vs_spy']:>10.1f}%")
    print(f"{'Cash Periods':<30} {metrics['cash_periods']:>6d} / {metrics['n_periods']}")
    print(f"{'Avg Stocks (invested)':<30} {metrics['avg_stocks_when_invested']:>12.1f}")

    if metrics.get("annual_returns"):
        print(f"\n{'Year':<8} {'QARP':>8} {'SPY':>8} {'Excess':>8}")
        print("-" * 36)
        for ar in metrics["annual_returns"]:
            print(f"{ar['year']:<8} {ar['portfolio']:>7.1f}% {ar['spy']:>7.1f}% {ar['excess']:>+7.1f}%")


def main():
    parser = argparse.ArgumentParser(description="QARP backtest via TradingStudio API")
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
        universe_name = "US_MAJOR"

    print("=" * 60)
    print("QARP BACKTEST via TradingStudio API")
    print(f"Universe: {universe_name}" + (f" ({', '.join(exchanges)})" if exchanges else ""))
    print(f"Signal: Piotroski >= {PIOTROSKI_MIN}, ROE > {ROE_MIN*100:.0f}%, "
          f"D/E < {DE_MAX}, CR > {CR_MIN}, IQ > {IQ_MIN}, "
          f"P/E {PE_MIN}-{PE_MAX}, MCap > ${MKTCAP_MIN/1e9:.0f}B")
    print("=" * 60)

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
    print("\nPhase 2: Running backtest...")
    t1 = time.time()
    results = run_backtest(con, verbose=args.verbose)
    bt_time = time.time() - t1
    print(f"Backtest completed in {bt_time:.0f}s")

    # Phase 3: Compute and display metrics
    metrics = compute_metrics(results, universe_name)
    print_results(metrics)

    total_time = time.time() - t0
    print(f"\nTotal time: {total_time:.0f}s (fetch: {fetch_time:.0f}s, backtest: {bt_time:.0f}s)")

    # Save results
    if args.output:
        with open(args.output, "w") as f:
            json.dump(metrics, f, indent=2)
        print(f"\nResults saved to {args.output}")

    con.close()
    print("\nData: TradingStudio (tradingstudio.finance)")


if __name__ == "__main__":
    main()
