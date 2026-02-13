# ts-backtests

Reproducible quantitative strategy backtests using the [TradingStudio](https://tradingstudio.finance) SQL API.

Every script in this repo fetches data through the TradingStudio API, caches it locally in DuckDB, and runs the backtest on your machine. Same data, same results as the blog posts.

## Strategies

| Strategy | Backtest | Screen | Description |
|----------|----------|--------|-------------|
| [QARP](qarp/) | `qarp/backtest.py` | `qarp/screen.py` | Quality at a Reasonable Price. 7-factor signal combining Piotroski F-Score, ROE, D/E, P/E, current ratio, income quality, and market cap. Semi-annual rebalance, 2000-2025. |
| [Piotroski](piotroski/) | `piotroski/backtest.py` | `piotroski/screen.py` | Piotroski F-Score applied to value stocks. Bottom 20% by P/B, 9-signal scoring, annual April rebalance. Three portfolio tracks: Score 8-9, Score 0-2, All Value. 1985-2025. |

## Setup

```bash
# 1. Clone
git clone https://github.com/tradingstudio-hq/ts-backtests.git
cd ts-backtests

# 2. Install dependencies
pip install -r requirements.txt

# 3. Set your API key
export TS_API_KEY="your_key_here"
```

Get your API key at [tradingstudio.finance/settings/api-keys](https://tradingstudio.finance/settings/api-keys).

## Usage

### Run a screen (instant, current data)

```bash
# QARP screen on US stocks
python3 qarp/screen.py

# Piotroski screen on US stocks
python3 piotroski/screen.py

# Screen Indian stocks
python3 qarp/screen.py --exchange BSE,NSE

# Screen all exchanges
python3 piotroski/screen.py --global
```

### Run a backtest (fetches historical data, runs locally)

```bash
# QARP backtest on US stocks (default)
python3 qarp/backtest.py

# Piotroski backtest with verbose output
python3 piotroski/backtest.py --verbose

# Backtest German stocks
python3 qarp/backtest.py --exchange XETRA

# Save results to JSON
python3 piotroski/backtest.py --output results.json
```

## How it works

1. **Fetch**: Scripts query TradingStudio's SQL API for historical financial data (income statements, balance sheets, cash flows, prices)
2. **Cache**: Data is loaded into a local in-memory DuckDB database
3. **Backtest**: Screening and return calculations run entirely on your machine
4. **Results**: Summary statistics printed to console, optionally saved to JSON

API cost per backtest run is roughly $0.30-0.50 depending on universe size.

## Project structure

```
ts-backtests/
  ts_client.py            # Shared TradingStudio API client
  requirements.txt        # requests, duckdb
  qarp/
    backtest.py           # Full QARP backtest (2000-2025)
    screen.py             # Current QARP screen
    generate_charts.py    # Regenerate all charts from results
    README.md             # Strategy details
    results/              # Pre-computed backtest results
    charts/               # Generated charts for blog posts
  piotroski/
    backtest.py           # Full Piotroski backtest (1985-2025)
    screen.py             # Current Piotroski screen
    README.md             # Strategy details
```

## License

MIT
