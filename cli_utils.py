"""Shared CLI utilities for backtest scripts.

Common argument parsing, exchange presets, output formatting, and result saving.
Used by all strategy backtests (qarp/, piotroski/, low-pe/, etc.).

Usage:
    from cli_utils import add_common_args, resolve_exchanges, save_results

    parser = argparse.ArgumentParser()
    add_common_args(parser)
    # ... add strategy-specific args ...
    args = parser.parse_args()

    exchanges, universe_name = resolve_exchanges(args)
"""

import argparse
import json
import os


# Exchange presets for CLI convenience
EXCHANGE_PRESETS = {
    # North America
    "us": {"name": "US_MAJOR", "exchanges": ["NYSE", "NASDAQ", "AMEX"]},
    "nyse": {"name": "NYSE", "exchanges": ["NYSE"]},
    "nasdaq": {"name": "NASDAQ", "exchanges": ["NASDAQ"]},
    "canada": {"name": "Canada", "exchanges": ["TSX", "TSXV"]},
    # Europe
    "uk": {"name": "LSE", "exchanges": ["LSE"]},
    "germany": {"name": "XETRA", "exchanges": ["XETRA"]},
    "france": {"name": "PAR", "exchanges": ["PAR"]},
    "switzerland": {"name": "SIX", "exchanges": ["SIX"]},
    "sweden": {"name": "STO", "exchanges": ["STO"]},
    "norway": {"name": "OSL", "exchanges": ["OSL"]},
    # Asia-Pacific
    "india": {"name": "India", "exchanges": ["BSE", "NSE"]},
    "china": {"name": "China", "exchanges": ["SHZ", "SHH"]},
    "hongkong": {"name": "HKSE", "exchanges": ["HKSE"]},
    "japan": {"name": "JPX", "exchanges": ["JPX"]},
    "korea": {"name": "KSC", "exchanges": ["KSC"]},
    "australia": {"name": "ASX", "exchanges": ["ASX"]},
    "taiwan": {"name": "Taiwan", "exchanges": ["TAI", "TWO"]},
    "thailand": {"name": "SET", "exchanges": ["SET"]},
    "singapore": {"name": "SGX", "exchanges": ["SGX"]},
    # Other
    "brazil": {"name": "SAO", "exchanges": ["SAO"]},
    "mexico": {"name": "BMV", "exchanges": ["BMV"]},
    "southafrica": {"name": "JSE", "exchanges": ["JSE"]},
    "saudi": {"name": "SAU", "exchanges": ["SAU"]},
    "israel": {"name": "TLV", "exchanges": ["TLV"]},
}


def add_common_args(parser):
    """Add common CLI arguments used by all backtest scripts.

    Adds: --exchange, --preset, --global, --api-key, --base-url,
          --output, --verbose, --risk-free-rate, --frequency, --no-costs
    """
    # Exchange selection
    parser.add_argument("--exchange", type=str,
                        help="Exchange code(s), comma-separated (e.g. BSE,NSE)")
    parser.add_argument("--preset", type=str, choices=sorted(EXCHANGE_PRESETS.keys()),
                        help="Use a preset exchange group")
    parser.add_argument("--global", dest="global_bt", action="store_true",
                        help="Backtest all exchanges (no filter)")

    # API
    parser.add_argument("--api-key", type=str,
                        help="API key (or set TS_API_KEY env var)")
    parser.add_argument("--base-url", type=str,
                        help="API base URL")

    # Output
    parser.add_argument("--output", type=str,
                        help="Output JSON file for results")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Verbose output")

    # Parameters
    parser.add_argument("--risk-free-rate", type=float, default=0.02,
                        help="Annual risk-free rate (default: 0.02 = 2%%)")
    parser.add_argument("--frequency", type=str,
                        choices=["monthly", "quarterly", "semi-annual", "annual"],
                        help="Rebalancing frequency (overrides strategy default)")
    parser.add_argument("--no-costs", action="store_true",
                        help="Disable transaction costs (academic baseline)")


def resolve_exchanges(args, default_exchanges=None, default_name="US_MAJOR"):
    """Parse exchange arguments and return (exchange_list, universe_name).

    Args:
        args: parsed argparse namespace
        default_exchanges: list[str] or None - default if nothing specified
        default_name: str - default universe name

    Returns:
        tuple(list[str] | None, str) - (exchanges, universe_name)
        exchanges is None for global mode.
    """
    if default_exchanges is None:
        default_exchanges = ["NYSE", "NASDAQ", "AMEX"]

    if args.global_bt:
        return None, "Global"
    elif args.preset:
        preset = EXCHANGE_PRESETS[args.preset]
        return preset["exchanges"], preset["name"]
    elif args.exchange:
        exchanges = [e.strip().upper() for e in args.exchange.split(",")]
        name = "_".join(exchanges) if len(exchanges) > 1 else exchanges[0]
        return exchanges, name
    else:
        return default_exchanges, default_name


def save_results(metrics, period_results, output_dir, universe_name,
                 strategy_name="strategy"):
    """Save backtest results to JSON and CSV files.

    Creates:
        - {output_dir}/returns_{universe_name}.csv
        - {output_dir}/{strategy_name}_metrics_{universe_name}.json (if output_dir specified)

    Args:
        metrics: dict - from compute_metrics()
        period_results: list[dict] - raw period-level results
        output_dir: str - directory to save files
        universe_name: str - e.g. "US_MAJOR", "BSE"
        strategy_name: str - e.g. "qarp", "piotroski"
    """
    os.makedirs(output_dir, exist_ok=True)

    # Save metrics JSON
    json_path = os.path.join(output_dir, f"{strategy_name}_metrics_{universe_name}.json")
    with open(json_path, "w") as f:
        json.dump(metrics, f, indent=2, default=str)
    print(f"  Metrics saved to {json_path}")

    # Save period-level CSV
    csv_path = os.path.join(output_dir, f"returns_{universe_name}.csv")
    if period_results:
        headers = list(period_results[0].keys())
        with open(csv_path, "w") as f:
            f.write(",".join(headers) + "\n")
            for row in period_results:
                values = [str(row.get(h, "")) for h in headers]
                f.write(",".join(values) + "\n")
        print(f"  Returns saved to {csv_path}")


def print_header(strategy_name, universe_name, exchanges, signal_desc):
    """Print standard backtest header.

    Args:
        strategy_name: str - e.g. "QARP BACKTEST"
        universe_name: str - e.g. "US_MAJOR"
        exchanges: list[str] or None
        signal_desc: str - signal description
    """
    print("=" * 65)
    print(f"  {strategy_name}")
    ex_str = f" ({', '.join(exchanges)})" if exchanges else ""
    print(f"  Universe: {universe_name}{ex_str}")
    print(f"  Signal: {signal_desc}")
    print("=" * 65)
