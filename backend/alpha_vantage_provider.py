"""Read-only Alpha Vantage daily FX data provider.

This module is deliberately separate from the MetaApi 5-minute
signal provider. It never connects to a broker or submits orders.
"""

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "backend" / "config.json"
load_dotenv(BASE_DIR / ".env")


def fetch_daily_candles():
    """Return validated daily EUR/USD candles from Alpha Vantage."""
    api_key = os.getenv("ALPHA_VANTAGE_API_KEY")
    if not api_key:
        raise RuntimeError("Alpha Vantage API key is missing.")

    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)

    symbol = config.get("market", {}).get("symbol", "EURUSD")
    if symbol != "EURUSD":
        raise RuntimeError(
            "Alpha Vantage daily provider is restricted to EURUSD."
        )

    params = {
        "function": "FX_DAILY",
        "from_symbol": "EUR",
        "to_symbol": "USD",
        "outputsize": "compact",
        "apikey": api_key,
    }
    url = (
        "https://www.alphavantage.co/query?"
        + urllib.parse.urlencode(params)
    )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "ForexTrackerV2/1.0"},
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        # Do not include exception text: URLs may contain the API key.
        raise RuntimeError(
            f"Alpha Vantage request failed ({type(exc).__name__})."
        ) from None

    series = payload.get("Time Series FX (Daily)")
    if not isinstance(series, dict) or not series:
        for field in ("Error Message", "Note", "Information"):
            if field in payload:
                raise RuntimeError(
                    f"Alpha Vantage rejected the request "
                    f"({field} field present)."
                )
        raise RuntimeError("Alpha Vantage returned no daily candle series.")

    rows = []
    for timestamp, values in series.items():
        try:
            row = {
                "datetime": pd.to_datetime(
                    timestamp, utc=True, errors="raise"
                ),
                "open": float(values["1. open"]),
                "high": float(values["2. high"]),
                "low": float(values["3. low"]),
                "close": float(values["4. close"]),
            }
        except (KeyError, TypeError, ValueError):
            raise RuntimeError(
                "Alpha Vantage returned a malformed daily candle."
            ) from None

        prices = [row["open"], row["high"], row["low"], row["close"]]
        if any(not pd.notna(price) or price <= 0 for price in prices):
            raise RuntimeError("Daily candle contains invalid prices.")

        if (
            row["high"] < max(row["open"], row["close"])
            or row["low"] > min(row["open"], row["close"])
            or row["high"] < row["low"]
        ):
            raise RuntimeError("Daily candle OHLC values are inconsistent.")

        rows.append(row)

    df = (
        pd.DataFrame(rows)
        .sort_values("datetime")
        .drop_duplicates(subset=["datetime"], keep="last")
        .reset_index(drop=True)
    )

    if len(df) < 60:
        raise RuntimeError(
            f"Only {len(df)} valid daily candles received; "
            "at least 60 are required."
        )

    latest = df["datetime"].iloc[-1].to_pydatetime()
    age_minutes = (
        datetime.now(timezone.utc) - latest
    ).total_seconds() / 60

    if age_minutes < 0:
        raise RuntimeError("Alpha Vantage returned a future-dated candle.")

    max_age = config.get("data", {}).get(
        "max_candle_age_minutes", {}
    ).get("1d", 4320)

    if age_minutes > float(max_age):
        raise RuntimeError(
            f"Latest daily candle is stale: {age_minutes:.1f} minutes old."
        )

    return "EURUSD", "1d", df


def get_daily_candles():
    """Synchronous entry point for read-only scripts."""
    return fetch_daily_candles()


if __name__ == "__main__":
    symbol, timeframe, candles = get_daily_candles()
    print(f"Symbol: {symbol}")
    print(f"Timeframe: {timeframe}")
    print(f"Daily candles received: {len(candles)}")
    print(candles.tail(1).to_string(index=False))
