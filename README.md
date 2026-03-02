# ts-backtests (Deprecated)

> **This repo has moved to [ceta-research/backtests](https://github.com/ceta-research/backtests).** This repo is no longer maintained.

Reproducible quantitative strategy backtests. Each script fetches financial data, caches it locally in DuckDB, and runs the backtest on your machine.

## Strategies

| Strategy | Backtest | Screen | Description |
|----------|----------|--------|-------------|
| [QARP](qarp/) | `qarp/backtest.py` | `qarp/screen.py` | Quality at a Reasonable Price. 7-factor signal combining Piotroski F-Score, ROE, D/E, P/E, current ratio, income quality, and market cap. Semi-annual rebalance, 2000-2025. |
| [Piotroski](piotroski/) | `piotroski/backtest.py` | `piotroski/screen.py` | Piotroski F-Score applied to value stocks. Bottom 20% by P/B, 9-signal scoring, annual April rebalance. Three portfolio tracks: Score 8-9, Score 0-2, All Value. 1985-2025. |
| [Low P/E](low-pe/) | `low-pe/backtest.py` | `low-pe/screen.py` | Classic value investing. P/E < 15, ROE > 10%, D/E < 1.0, top 30 by lowest P/E. Quarterly rebalance, 2000-2025. |

## Quick start

```bash
# 1. Clone
git clone https://github.com/tradingstudio-hq/ts-backtests.git
cd ts-backtests

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure your data source (see "Data sources" below)
export TS_API_KEY="your_key_here"

# 4. Run
python3 qarp/backtest.py
python3 low-pe/screen.py
python3 piotroski/backtest.py --verbose
```

## Data sources

### TradingStudio (default)

Set `TS_API_KEY` and run. Scripts use the [TradingStudio](https://tradingstudio.finance) SQL API out of the box.

```bash
export TS_API_KEY="your_key_here"
python3 qarp/backtest.py
```

The client supports two formats:
- **JSON** (default): For quick queries, returns `list[dict]`. Easy iteration.
- **Parquet** (bulk): For backtests, returns raw bytes. 10-100x smaller payloads, loads directly into DuckDB.

Backtest scripts use parquet internally for efficiency. The API stores results as parquet natively; JSON/CSV are converted on demand.

### Swapping providers

Each backtest has a `fetch_data_via_api()` function that loads data into DuckDB tables. Replace that function to use a different source. The docstring in each script documents the exact table schemas required.

### CSV / Parquet (bring your own data)

```python
import duckdb
con = duckdb.connect(":memory:")
con.execute("CREATE TABLE prices_cache AS SELECT * FROM read_csv('my_prices.csv')")
con.execute("CREATE TABLE income_cache AS SELECT * FROM read_parquet('financials/*.parquet')")
# ... populate remaining tables, then pass `con` to run_backtest()
```

## Common CLI flags

All backtests share these flags (via `cli_utils.py`):

```bash
# Exchange selection
python3 qarp/backtest.py --exchange BSE,NSE          # Specific exchanges
python3 qarp/backtest.py --preset india               # Exchange preset
python3 qarp/backtest.py --global                     # All exchanges

# Parameters
python3 qarp/backtest.py --frequency quarterly         # Rebalancing frequency
python3 qarp/backtest.py --risk-free-rate 0.0          # Risk-free rate (default: 2%)
python3 low-pe/backtest.py --no-costs                  # Disable transaction costs

# Output
python3 qarp/backtest.py --output results.json --verbose
```

Available presets: `us`, `india`, `china`, `japan`, `korea`, `uk`, `germany`, `france`, `australia`, `canada`, `brazil`, `hongkong`, `taiwan`, `thailand`, `singapore`, and more. See `cli_utils.py` for the full list.

## How it works

1. **Fetch**: Scripts query your configured data source for historical financial data
2. **Cache**: Data is loaded into a local in-memory DuckDB database
3. **Backtest**: Screening and return calculations run entirely on your machine
4. **Results**: Summary statistics printed to console, optionally saved to JSON

See [METHODOLOGY.md](METHODOLOGY.md) for complete backtesting methodology, metrics definitions, and exchange coverage.

## Project structure

```
ts-backtests/
  METHODOLOGY.md          # Complete backtesting methodology
  metrics.py              # Shared metrics computation (Sharpe, Sortino, Calmar, etc.)
  data_utils.py           # Data loading, price lookups, rebalance dates
  costs.py                # Transaction cost models (size-tiered, flat)
  cli_utils.py            # Shared CLI args, exchange presets
  ts_client.py            # TradingStudio API client (default data provider)
  requirements.txt        # requests, duckdb
  qarp/
    backtest.py           # Full QARP backtest (2000-2025)
    screen.py             # Current QARP screen
    generate_charts.py    # Regenerate all charts from results
    README.md             # Strategy details
    results/              # Pre-computed backtest results
    charts/               # Generated charts
  piotroski/
    backtest.py           # Full Piotroski backtest (1985-2025)
    screen.py             # Current Piotroski screen
    README.md             # Strategy details
  low-pe/
    backtest.py           # Full Low P/E backtest (2000-2025)
    screen.py             # Current Low P/E screen
    generate_charts.py    # Regenerate all charts from results
    README.md             # Strategy details
    results/              # Pre-computed backtest results
    charts/               # Generated charts
```

## Metrics

All backtests compute a comprehensive metrics suite via the shared `metrics.py` module:

**Risk-adjusted:** Sharpe Ratio, Sortino Ratio, Calmar Ratio
**Risk:** Max Drawdown, VaR 95%, CVaR 95%, Annualized Volatility
**Relative:** Information Ratio, Tracking Error, Up/Down Capture, Alpha, Beta
**Return:** CAGR, Total Return, Win Rate

See [METHODOLOGY.md](METHODOLOGY.md#metrics-suite) for all 17 Tier 1 + Tier 2 metrics with formulas.

## License

MIT
