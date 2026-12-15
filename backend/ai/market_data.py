"""Read-only multi-symbol historical candle collector for MetaApi."""

import asyncio
import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from metaapi_cloud_sdk import MetaApi


BASE_DIR = Path(__file__).resolve().parents[2]
OUTPUT_DIR = BASE_DIR / "data" / "forex_history"

SYMBOLS = ("EURUSD", "GBPUSD", "XAUUSD", "USDJPY", "GBPJPY")
TIMEFRAMES = ("5m", "15m", "1h", "4h")

TIMEFRAME_MINUTES = {
    "5m": 5,
    "15m": 15,
    "1h": 60,
    "4h": 240,
}

MAX_API_LIMIT = 1000
MINIMUM_CANDLES = 60
REQUEST_TIMEOUT_SECONDS = 20


def parse_timestamp(value):
    """Parse a candle timestamp and return an aware UTC datetime."""
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        result = datetime.fromisoformat(text)

    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)

    return result.astimezone(timezone.utc)


def validate_candle(candle):
    """Validate timestamp and OHLC values; return a normalized row."""
    if not isinstance(candle, dict):
        raise ValueError("Candle must be a dictionary.")

    timestamp = parse_timestamp(candle.get("time"))

    values = {}
    for field in ("open", "high", "low", "close"):
        try:
            value = float(candle[field])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Invalid candle field: {field}") from None

        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Non-positive or non-finite {field} price.")

        values[field] = value

    if values["high"] < values["low"]:
        raise ValueError("Candle high is below candle low.")

    if values["high"] < max(values["open"], values["close"]):
        raise ValueError("Candle high is below open or close.")

    if values["low"] > min(values["open"], values["close"]):
        raise ValueError("Candle low is above open or close.")

    return {
        "datetime": timestamp,
        **values,
    }


def normalize_candles(candles, timeframe, now=None):
    """Validate, remove forming candles and deduplicate by UTC timestamp."""
    if timeframe not in TIMEFRAME_MINUTES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")

    now = now or datetime.now(timezone.utc)
    now = parse_timestamp(now)
    duration = timedelta(minutes=TIMEFRAME_MINUTES[timeframe])

    rows = []
    for candle in candles:
        row = validate_candle(candle)

        if row["datetime"] > now:
            raise ValueError("Future-dated candle received.")

        # Candle timestamps represent candle opening times.
        if row["datetime"] + duration <= now:
            rows.append(row)

    if not rows:
        return pd.DataFrame(columns=["datetime", "open", "high", "low", "close"])

    df = pd.DataFrame(rows)
    df = (
        df.sort_values("datetime")
        .drop_duplicates(subset=["datetime"], keep="last")
        .reset_index(drop=True)
    )
    return df


async def fetch_symbol_timeframe(
    account,
    symbol,
    timeframe,
    candle_count=2000,
    min_candles=MINIMUM_CANDLES,
    now=None,
):
    """Fetch historical candles backwards, using pages of at most 1,000."""
    if timeframe not in TIMEFRAME_MINUTES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")

    if not isinstance(candle_count, int) or candle_count < 1:
        raise ValueError("candle_count must be a positive integer.")

    if candle_count > 10000:
        raise ValueError("candle_count cannot exceed 10,000.")

    if min_candles < 1 or min_candles > candle_count:
        raise ValueError("Invalid minimum candle requirement.")

    now = parse_timestamp(now or datetime.now(timezone.utc))
    collected = []
    start_time = None
    previous_oldest = None

    while True:
        current = normalize_candles(collected, timeframe, now)

        if len(current) >= candle_count:
            break

        remaining = candle_count - len(current)
        limit = min(MAX_API_LIMIT, remaining + 1)

        page = await asyncio.wait_for(
            account.get_historical_candles(
                symbol,
                timeframe,
                start_time=start_time,
                limit=limit,
            ),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

        if not page:
            break

        page_times = []
        for candle in page:
            row = validate_candle(candle)
            page_times.append(row["datetime"])
            collected.append(candle)

        oldest = min(page_times)

        if previous_oldest is not None and oldest >= previous_oldest:
            raise RuntimeError(
                f"Historical pagination made no progress for {symbol} {timeframe}."
            )

        previous_oldest = oldest
        start_time = oldest - timedelta(milliseconds=1)

        if len(page) < limit:
            break

    result = normalize_candles(collected, timeframe, now)

    if len(result) < min_candles:
        raise RuntimeError(
            f"Insufficient closed candles for {symbol} {timeframe}: "
            f"{len(result)} available; {min_candles} required."
        )

    return result.tail(candle_count).reset_index(drop=True)



def save_dataset(symbol, timeframe, dataframe, output_dir=OUTPUT_DIR):
    """Save a dataset without overwriting an existing file."""
    import tempfile

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / f"{symbol}_{timeframe}.csv"

    export = dataframe.copy()
    export.insert(0, "timeframe", timeframe)
    export.insert(0, "symbol", symbol)
    export["datetime"] = pd.to_datetime(export["datetime"], utc=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=output_dir,
    )
    os.close(fd)
    temporary = Path(temporary_name)

    created_destination = False

    try:
        export.to_csv(temporary, index=False)

        with temporary.open("rb") as source_file:
            with destination.open("xb") as target:
                created_destination = True
                while True:
                    chunk = source_file.read(1024 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)

    except FileExistsError:
        raise FileExistsError(
            f"Dataset already exists; refusing to overwrite: {destination}"
        ) from None
    except Exception:
        if created_destination:
            destination.unlink(missing_ok=True)
        raise
    finally:
        temporary.unlink(missing_ok=True)

    return destination


def validate_saved_dataset(path, symbol, timeframe):
    """Validate a saved CSV before allowing a collection to be published."""
    path = Path(path)
    df = pd.read_csv(path)

    required = {
        "symbol", "timeframe", "datetime",
        "open", "high", "low", "close",
    }
    if not required.issubset(df.columns):
        raise ValueError(f"Missing required columns in {path.name}")

    if df.empty or len(df) < MINIMUM_CANDLES:
        raise ValueError(f"Insufficient rows in {path.name}")

    if not df["symbol"].eq(symbol).all():
        raise ValueError(f"Unexpected symbol in {path.name}")

    if not df["timeframe"].eq(timeframe).all():
        raise ValueError(f"Unexpected timeframe in {path.name}")

    timestamps = pd.to_datetime(df["datetime"], utc=True, errors="coerce")
    if timestamps.isna().any():
        raise ValueError(f"Invalid timestamps in {path.name}")

    if not timestamps.is_monotonic_increasing:
        raise ValueError(f"Timestamps are not ordered in {path.name}")

    if timestamps.duplicated().any():
        raise ValueError(f"Duplicate timestamps in {path.name}")

    for field in ("open", "high", "low", "close"):
        values = pd.to_numeric(df[field], errors="coerce")
        if values.isna().any() or not values.map(math.isfinite).all():
            raise ValueError(f"Invalid {field} values in {path.name}")
        if (values <= 0).any():
            raise ValueError(f"Non-positive {field} values in {path.name}")

    if (df["high"] < df["low"]).any():
        raise ValueError(f"Invalid high/low values in {path.name}")

    if (df["high"] < df[["open", "close"]].max(axis=1)).any():
        raise ValueError(f"High below open/close in {path.name}")

    if (df["low"] > df[["open", "close"]].min(axis=1)).any():
        raise ValueError(f"Low above open/close in {path.name}")

    return {
        "rows": len(df),
        "first_candle": timestamps.iloc[0].isoformat(),
        "last_candle": timestamps.iloc[-1].isoformat(),
        "file": path.name,
    }


def write_run_manifest(directory, manifest):
    """Write a manifest inside a run directory."""
    manifest_path = Path(directory) / "manifest.json"
    temporary = Path(directory) / ".manifest.json.tmp"

    temporary.write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(manifest_path)
    return manifest_path


async def collect_all(candle_count=2000, output_dir=OUTPUT_DIR):
    """
    Collect all 20 datasets into a private staging directory.

    A run is published only after every dataset passes validation and
    a completed manifest has been written.
    """
    load_dotenv(BASE_DIR / ".env")

    token = os.getenv("METAAPI_TOKEN")
    account_id = os.getenv("METAAPI_ACCOUNT_ID")

    if not token or not account_id:
        raise RuntimeError("MetaApi credentials are missing.")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run_name = f"run-{run_id}"
    staging_dir = output_dir / f".{run_name}.partial"
    final_dir = output_dir / run_name

    # Exclusive directory creation prevents accidental reuse.
    staging_dir.mkdir(exist_ok=False)

    api = None
    connection = None
    results = {}
    manifest = {
        "run_id": run_id,
        "status": "incomplete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbols": list(SYMBOLS),
        "timeframes": list(TIMEFRAMES),
        "requested_candles": candle_count,
        "expected_datasets": len(SYMBOLS) * len(TIMEFRAMES),
        "completed_datasets": 0,
        "datasets": {},
    }

    try:
        api = MetaApi(token)

        account = await asyncio.wait_for(
            api.metatrader_account_api.get_account(account_id),
            timeout=10,
        )

        connection = account.get_rpc_connection()

        await asyncio.wait_for(connection.connect(), timeout=10)

        await asyncio.wait_for(
            connection.wait_synchronized(timeout_in_seconds=15),
            timeout=15,
        )

        for symbol in SYMBOLS:
            for timeframe in TIMEFRAMES:
                key = f"{symbol}_{timeframe}"
                print(f"[FETCH] {key}", flush=True)

                df = await fetch_symbol_timeframe(
                    account,
                    symbol,
                    timeframe,
                    candle_count=candle_count,
                )

                path = save_dataset(
                    symbol,
                    timeframe,
                    df,
                    output_dir=staging_dir,
                )

                details = validate_saved_dataset(path, symbol, timeframe)

                results[key] = details
                manifest["datasets"][key] = details
                manifest["completed_datasets"] = len(results)

                print(
                    f"[VALIDATED] {key}: {details['rows']} candles",
                    flush=True,
                )

        expected = len(SYMBOLS) * len(TIMEFRAMES)

        if len(results) != expected:
            raise RuntimeError(
                f"Incomplete collection: {len(results)}/{expected} datasets."
            )

        manifest["status"] = "complete"
        manifest["completed_at"] = datetime.now(timezone.utc).isoformat()

        write_run_manifest(staging_dir, manifest)

        # The final run directory is unique. Both directories are on
        # the same filesystem, so directory rename publishes the run
        # as one completed unit.
        if final_dir.exists():
            raise FileExistsError(f"Run destination already exists: {final_dir}")

        staging_dir.rename(final_dir)

        for details in results.values():
            details["file"] = str(final_dir / details["file"])

        print(
            f"[PUBLISHED] Complete collection: {final_dir}",
            flush=True,
        )

        return results

    except Exception as exc:
        manifest["status"] = "incomplete"
        manifest["failed_at"] = datetime.now(timezone.utc).isoformat()
        manifest["error_type"] = type(exc).__name__
        manifest["error"] = str(exc)[:500]

        try:
            write_run_manifest(staging_dir, manifest)
        except Exception as manifest_error:
            print(
                f"[RECOVERY] Could not write incomplete manifest: "
                f"{manifest_error!r}",
                flush=True,
            )

        print(
            f"[INCOMPLETE] Staging data preserved at {staging_dir}",
            flush=True,
        )
        raise

    finally:
        if connection is not None:
            try:
                await asyncio.wait_for(connection.close(), timeout=5)
            except Exception as exc:
                print(f"[CLEANUP] RPC close issue: {exc!r}", flush=True)

        try:
            websocket = getattr(api, "_metaapi_websocket_client", None)

            if websocket is not None:
                latency_monitor = getattr(api, "_latency_monitor", None)

                if latency_monitor is not None:
                    websocket.remove_latency_listener(latency_monitor)

                websocket.stop()

                terminal_manager = getattr(api, "_terminal_hash_manager", None)
                if terminal_manager is not None:
                    terminal_manager._stop()

                await asyncio.wait_for(websocket.close(), timeout=5)

        except Exception as exc:
            print(f"[CLEANUP] SDK shutdown issue: {exc!r}", flush=True)

if __name__ == "__main__":
    collected = asyncio.run(collect_all())
    print("\n=== COLLECTION SUMMARY ===")
    for name, details in collected.items():
        print(name, details)
