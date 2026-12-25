"""Persistent, read-only Forex signal monitor. Never submits orders."""

import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import signal
from datetime import datetime, timezone
from pathlib import Path

from backend.db_config import database_is_configured
from backend.analysis import analyze_candles
from backend.data_provider import get_candles
from backend.intelligence.event_bus import Event, event_bus
from backend.intelligence.indicator_consensus import register_indicator_consensus
from backend.intelligence.strategy_evaluator import register_strategy_evaluator
from backend.intelligence.event_store import (
    initialize_event_store,
    append_intelligence_event,
    load_recent_intelligence_events,
)
from backend.monitor_control import (
    initialize_monitor_control,
    get_monitor_control_state,
    update_worker_status,
    update_metaapi_status,
)

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "backend" / "config.json"
STOP_EVENT = None
STOP_LOOP = None
_indicator_consensus_subscription_id = None
_strategy_evaluator_subscription_id = None
_intelligence_persistence_subscription_id = None

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
MONITOR_LOG = LOG_DIR / "monitor.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

# Reduce third-party WebSocket logging to prevent sensitive URL details
# from appearing in application logs. Warnings and errors remain visible.
for logger_name in (
    "engineio",
    "engineio.client",
    "socketio",
    "socketio.client",
    "aiohttp.websocket",
):
    logging.getLogger(logger_name).setLevel(logging.WARNING)


root_logger = logging.getLogger()
if not any(
    getattr(handler, "_forex_monitor_file_handler", False)
    for handler in root_logger.handlers
):
    file_handler = RotatingFileHandler(
        MONITOR_LOG,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"
        )
    )
    setattr(file_handler, "_forex_monitor_file_handler", True)
    root_logger.addHandler(file_handler)

logger = logging.getLogger("forex-monitor")


def load_config():
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def get_history_path(config):
    configured_path = config.get("monitor", {}).get(
        "signal_history_file",
        "data/signal_history.jsonl",
    )
    path = Path(configured_path)

    if not path.is_absolute():
        path = BASE_DIR / path

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_last_processed_candle(history_path, symbol, timeframe):
    """Recover the most recent processed candle after a restart."""
    if not history_path.exists():
        return None

    try:
        with history_path.open("rb") as file:
            file.seek(0, 2)
            position = file.tell()
            chunk_size = 4096
            data = b""

            while position > 0:
                read_size = min(chunk_size, position)
                position -= read_size
                file.seek(position)
                data = file.read(read_size) + data

                lines = data.splitlines()
                if position > 0:
                    data = lines[0] if lines else b""
                    lines = lines[1:]

                for line in reversed(lines):
                    try:
                        record = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue

                    if (
                        record.get("symbol") == symbol
                        and record.get("timeframe") == timeframe
                        and record.get("candle_id")
                    ):
                        return record["candle_id"]

            if data:
                try:
                    record = json.loads(data.decode("utf-8"))
                    if (
                        record.get("symbol") == symbol
                        and record.get("timeframe") == timeframe
                    ):
                        return record.get("candle_id")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    pass

    except OSError:
        logger.exception("Could not restore previous candle from history.")

    return None


def append_history(history_path, record, max_entries):
    """Append one record and keep the history within its configured limit."""
    with history_path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, default=str) + "\n")
        file.flush()

    if max_entries <= 0:
        return

    with history_path.open("r", encoding="utf-8") as file:
        lines = file.readlines()

    if len(lines) > max_entries:
        temporary_path = history_path.with_suffix(
            history_path.suffix + ".tmp"
        )
        with temporary_path.open("w", encoding="utf-8") as file:
            file.writelines(lines[-max_entries:])
        temporary_path.replace(history_path)



def _database_history_enabled():
    """Return whether PostgreSQL history storage is configured."""
    return database_is_configured()


def _publish_indicator_event(
    symbol, timeframe, candle_time, candle_id, result
):
    """Publish saved indicator results for research subscribers."""
    payload = {
        "symbol": symbol,
        "timeframe": timeframe,
        "candle_time": str(candle_time),
        "candle_id": candle_id,
        "ema20": float(result["ema20"]),
        "ema50": float(result["ema50"]),
        "rsi14": float(result["rsi14"]),
        "atr14": float(result["atr14"]),
        "signal": result.get("signal", "UNKNOWN"),
    }

    try:
        event_bus.publish("indicator.updated", payload)
        logger.info("Indicator event published: %s", candle_id)
        return True
    except Exception:
        logger.exception(
            "Indicator event publication failed: %s", candle_id
        )
        return False


def _persist_intelligence_event(event):
    """Persist research events without interrupting the monitor."""
    try:
        if event.event_type not in {
            "indicator.updated",
            "indicator.consensus",
            "strategy.evaluated",
        }:
            return

        inserted = append_intelligence_event(event)

        if inserted:
            logger.info(
                "Intelligence event persisted: type=%s id=%s",
                event.event_type,
                event.event_id,
            )
        else:
            logger.info(
                "Intelligence event already exists: id=%s",
                event.event_id,
            )

    except Exception:
        logger.exception(
            "Intelligence event persistence failed: type=%s id=%s",
            getattr(event, "event_type", "UNKNOWN"),
            getattr(event, "event_id", "UNKNOWN"),
        )


def _restore_intelligence_history(rows):
    """Restore persisted research events without republishing them."""
    restored_events = []

    for row in reversed(rows):
        if not isinstance(row, dict) or row.get("research_only") is not True:
            continue

        restored_events.append(
            Event(
                event_id=row["event_id"],
                event_type=row["event_type"],
                timestamp=row["created_at"],
                payload=row["payload"],
            )
        )

    restored_count = event_bus.restore_history(restored_events)

    logger.info(
        "Restored %s historical intelligence events.",
        restored_count,
    )
    return restored_count


async def monitor():

    global STOP_EVENT, STOP_LOOP
    global _indicator_consensus_subscription_id
    global _strategy_evaluator_subscription_id
    global _intelligence_persistence_subscription_id
    STOP_EVENT = asyncio.Event()
    STOP_LOOP = asyncio.get_running_loop()

    if _indicator_consensus_subscription_id is None:
        _indicator_consensus_subscription_id = register_indicator_consensus()
        logger.info("Indicator consensus subscriber registered.")

    if _strategy_evaluator_subscription_id is None:
        _strategy_evaluator_subscription_id = register_strategy_evaluator()
        logger.info("Strategy evaluator subscriber registered.")
    config = load_config()
    market = config["market"]
    timeframe = market["timeframe"]
    configured_symbol = market["symbol"]
    monitor_config = config.get("monitor", {})
    paper_config = config.get("paper_trading", {})
    automatic_paper_entries = (
        paper_config.get("automatic_entries", False) is True
    )

    poll_seconds = max(
        30,
        int(monitor_config.get("poll_seconds", 60)),
    )
    max_history_entries = int(
        monitor_config.get("max_history_entries", 5000)
    )
    history_path = get_history_path(config)
    use_database = _database_history_enabled()
    control_enabled = use_database

    if control_enabled:
        await asyncio.to_thread(initialize_monitor_control)
        await asyncio.to_thread(update_worker_status, "starting")
        logger.info("Shared PostgreSQL monitor controls are enabled.")

    if use_database:
        from backend.history_store import (
            initialize_history_store,
            load_last_processed_candle as load_database_last_candle,
        )

        # If PostgreSQL is configured but unavailable, do not silently
        # fall back to temporary local-only persistence.
        await asyncio.to_thread(initialize_history_store)
        await asyncio.to_thread(initialize_event_store)

        persisted_events = await asyncio.to_thread(
            load_recent_intelligence_events,
            500,
        )

        restored_count = _restore_intelligence_history(
            persisted_events
        )

        logger.info("PostgreSQL intelligence event storage is enabled.")

        if _intelligence_persistence_subscription_id is None:
            _intelligence_persistence_subscription_id = event_bus.subscribe(
                "*",
                _persist_intelligence_event,
            )
            logger.info("Intelligence event persistence subscriber registered.")

        if database_is_configured():
            from backend.paper_trading import initialize_paper_store
            await asyncio.to_thread(initialize_paper_store)
            logger.info("PostgreSQL paper-trade storage is enabled.")

        last_processed_candle = await asyncio.to_thread(
            load_database_last_candle,
            configured_symbol,
            timeframe,
        )
        logger.info("PostgreSQL signal history is enabled.")
    else:
        last_processed_candle = load_last_processed_candle(
            history_path,
            configured_symbol,
            timeframe,
        )

    if last_processed_candle:
        logger.info(
            "Restored last processed candle: %s",
            last_processed_candle,
        )
    else:
        logger.info("No previous candle record found.")

    logger.info(
        "Read-only monitor started for %s (%s). "
        "Order submission is disabled. History: %s",
        configured_symbol,
        timeframe,
        history_path,
    )

    while not STOP_EVENT.is_set():
        if control_enabled:
            try:
                control = await asyncio.to_thread(
                    get_monitor_control_state
                )

                if control["desired_state"] == "paused":
                    await asyncio.to_thread(
                        update_worker_status, "paused"
                    )
                    logger.info(
                        "Monitor paused by dashboard; no market data fetched."
                    )

                    try:
                        await asyncio.wait_for(
                            STOP_EVENT.wait(),
                            timeout=poll_seconds,
                        )
                    except asyncio.TimeoutError:
                        pass

                    continue

                await asyncio.to_thread(
                    update_worker_status, "running"
                )

            except Exception as exc:
                logger.exception(
                    "Monitor control check failed; "
                    "market-data polling is blocked."
                )

                try:
                    await asyncio.to_thread(
                        update_worker_status,
                        "error",
                        type(exc).__name__,
                    )
                except Exception:
                    logger.exception(
                        "Could not update monitor error status."
                    )

                try:
                    await asyncio.wait_for(
                        STOP_EVENT.wait(),
                        timeout=poll_seconds,
                    )
                except asyncio.TimeoutError:
                    pass

                continue

        try:
            try:
                symbol, returned_timeframe, candles = await asyncio.to_thread(
                    get_candles
                )
            except Exception as exc:
                if control_enabled:
                    try:
                        await asyncio.to_thread(
                            update_metaapi_status,
                            "failed",
                            type(exc).__name__,
                        )
                    except Exception:
                        logger.exception(
                            "Could not update MetaApi verification status."
                        )
                raise

            if candles is None or candles.empty:
                if control_enabled:
                    try:
                        await asyncio.to_thread(
                            update_metaapi_status,
                            "failed",
                            "EmptyCandles",
                        )
                    except Exception:
                        logger.exception(
                            "Could not update MetaApi verification status."
                        )
                logger.warning("No candles returned; skipping this cycle.")
            else:
                if control_enabled:
                    try:
                        await asyncio.to_thread(
                            update_metaapi_status,
                            "verified",
                        )
                    except Exception:
                        logger.exception(
                            "Could not update MetaApi verification status."
                        )
                candle_time = candles.iloc[-1]["datetime"]

                if hasattr(candle_time, "isoformat"):
                    candle_time = candle_time.isoformat()
                else:
                    candle_time = str(candle_time)

                candle_id = (
                    f"{symbol}:{returned_timeframe}:{candle_time}"
                )

                if use_database:
                    try:
                        from backend.paper_trading import (
                            update_open_paper_trades,
                        )
                        evaluated = await asyncio.to_thread(
                            update_open_paper_trades,
                            symbol,
                            returned_timeframe,
                            candles,
                        )
                        if evaluated:
                            logger.info(
                                "Paper positions evaluated: %s",
                                evaluated,
                            )
                    except Exception:
                        logger.exception(
                            "Paper-trade evaluation failed; "
                            "signal monitoring will continue."
                        )

                if candle_id == last_processed_candle:
                    logger.info(
                        "No new closed candle; waiting."
                    )
                else:
                    result = analyze_candles(candles)
                    signal_name = result.get("signal", "UNKNOWN")

                    record = {
                        "logged_at": datetime.now(
                            timezone.utc
                        ).isoformat(),
                        "symbol": symbol,
                        "timeframe": returned_timeframe,
                        "candle_time": candle_time,
                        "candle_id": candle_id,
                        "signal": signal_name,
                        "details": result,
                        "trading_enabled": False,
                        "order_submitted": False,
                    }

                    if use_database:
                        from backend.history_store import append_database_record

                        inserted = await asyncio.to_thread(
                            append_database_record,
                            record,
                            max_history_entries,
                        )

                        if not inserted:
                            logger.info(
                                "Duplicate candle already stored in PostgreSQL: %s",
                                candle_id,
                            )
                            last_processed_candle = candle_id
                            continue

                        # PostgreSQL is authoritative. A local mirror error
                        # must not cause a saved database record to be retried.
                        try:
                            await asyncio.to_thread(
                                append_history,
                                history_path,
                                record,
                                max_history_entries,
                            )
                        except OSError:
                            logger.exception(
                                "Signal is saved in PostgreSQL, but the "
                                "local JSONL mirror could not be updated."
                            )
                    else:
                        append_history(
                            history_path,
                            record,
                            max_history_entries,
                        )

                    last_processed_candle = candle_id

                    _publish_indicator_event(
                        symbol,
                        returned_timeframe,
                        candle_time,
                        candle_id,
                        result,
                    )

                    logger.info(
                        "Signal saved: symbol=%s timeframe=%s "
                        "candle=%s signal=%s",
                        symbol,
                        returned_timeframe,
                        candle_time,
                        signal_name,
                    )
                    logger.info(
                        "Signal details: %s",
                        json.dumps(result, default=str),
                    )

                    if automatic_paper_entries and use_database:
                        try:
                            from backend.paper_trading import (
                                try_start_paper_trade,
                            )

                            paper_payload = {
                                "symbol": symbol,
                                "timeframe": returned_timeframe,
                                "latest_candle": candle_time,
                                "signal": result,
                            }

                            paper_trade = await asyncio.to_thread(
                                try_start_paper_trade,
                                paper_payload,
                            )

                            if paper_trade:
                                logger.info(
                                    "Automatic virtual paper position opened: "
                                    "%s %s",
                                    symbol,
                                    signal_name,
                                )
                            else:
                                logger.info(
                                    "Automatic paper entry skipped: "
                                    "duplicate candle or open position."
                                )

                        except Exception:
                            logger.exception(
                                "Automatic paper entry failed; "
                                "signal monitoring will continue."
                            )

        except Exception as exc:
            logger.exception(
                "Monitoring cycle failed (%s). "
                "No order was submitted.",
                type(exc).__name__,
            )

        try:
            await asyncio.wait_for(
                STOP_EVENT.wait(),
                timeout=poll_seconds,
            )
        except asyncio.TimeoutError:
            pass

    if control_enabled:
        try:
            await asyncio.to_thread(
                update_worker_status, "stopped"
            )
        except Exception:
            logger.exception(
                "Could not record the worker shutdown status."
            )

    logger.info("Read-only monitor stopped.")


def request_stop(*_):
    """Request a graceful stop from a signal handler."""
    event = STOP_EVENT
    loop = STOP_LOOP

    if event is None or loop is None or loop.is_closed():
        return

    loop.call_soon_threadsafe(event.set)


if __name__ == "__main__":
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        asyncio.run(monitor())
    except KeyboardInterrupt:
        pass
