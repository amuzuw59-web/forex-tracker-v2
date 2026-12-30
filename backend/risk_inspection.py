"""Read-only MetaApi risk inspection for the configured market.

This script never submits, modifies, or closes orders.
Theoretical calculations do not authorize trading.
"""

import asyncio
import json
from datetime import datetime, timezone
import math
import os
from pathlib import Path
from typing import TypeGuard

from dotenv import load_dotenv
from metaapi_cloud_sdk.metaapi.models import MarginOrder

from backend.metaapi_session import MetaApiSession

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "backend" / "config.json"

def configured_symbol():
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)
    symbol = config.get("market", {}).get("symbol")
    if not isinstance(symbol, str) or not symbol.strip():
        raise RuntimeError("Risk inspection denied: market symbol is missing.")
    return symbol.strip()
load_dotenv(BASE_DIR / ".env")


def valid_positive_number(value: object) -> TypeGuard[int | float]:
    """Return True only for finite positive numeric values."""
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value > 0
    )


def main_values_are_valid(*values):
    return all(valid_positive_number(value) for value in values)


async def inspect_risk_data():
    token = os.getenv("METAAPI_TOKEN")
    account_id = os.getenv("METAAPI_ACCOUNT_ID")

    if not token or not account_id:
        raise RuntimeError(
            "MetaApi credentials are missing. Check your .env configuration."
        )

    symbol = configured_symbol()
    session = MetaApiSession(
        token,
        account_id,
        close_timeout=5,
        create_connection_on_enter=False,
    )
    session_entered = False
    session_exc_info = (None, None, None)

    try:
        await session.__aenter__()
        session_entered = True
        account = session.account

        # Wait for MetaApi to confirm broker connectivity before creating the
        # RPC connection and issuing RPC requests.
        await account.wait_connected()
        connection = session.create_connection()

        await session.connect(synchronization_timeout=30)

        info = await connection.get_account_information()
        quote = await connection.get_symbol_price(symbol)

        # Use MetaApi server time as the reference for quote freshness.
        server_time_data = await connection.get_server_time()
        quote_time = quote.get("time") if isinstance(quote, dict) else None
        server_time = (
            server_time_data.get("time")
            if isinstance(server_time_data, dict)
            else None
        )

        if not isinstance(quote_time, datetime):
            raise RuntimeError(
                "Risk inspection denied: quote timestamp is missing or invalid."
            )

        if not isinstance(server_time, datetime):
            raise RuntimeError(
                "Risk inspection denied: MetaApi server time is missing or invalid."
            )

        for label, timestamp in (
            ("Quote", quote_time),
            ("MetaApi server", server_time),
        ):
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise RuntimeError(
                    f"Risk inspection denied: {label} timestamp has no timezone."
                )

        quote_age = (
            server_time.astimezone(timezone.utc)
            - quote_time.astimezone(timezone.utc)
        ).total_seconds()

        if quote_age < 0 or quote_age > 60:
            raise RuntimeError(
                f"Risk inspection denied: quote age relative to MetaApi "
                f"server time is {quote_age:.1f}s; maximum permitted age is 60s."
            )

        spec = await connection.get_symbol_specification(symbol)

        equity = info.get("equity")
        currency = info.get("currency")
        profit_currency = spec.get("profitCurrency")
        margin_currency = spec.get("marginCurrency")
        base_currency = spec.get("baseCurrency")
        free_margin = info.get("freeMargin")
        bid = quote.get("bid")
        ask = quote.get("ask")
        contract_size = spec.get("contractSize")
        tick_size = spec.get("tickSize")
        loss_tick_value = quote.get("lossTickValue")
        profit_tick_value = quote.get("profitTickValue")
        min_volume = spec.get("minVolume")
        volume_step = spec.get("volumeStep")

        print(f"READ-ONLY {symbol} RISK INSPECTION")
        print("================================")
        print("Account type:", info.get("type"))
        print("Account currency:", currency)
        print("Symbol base currency:", base_currency)
        print("Symbol profit currency:", profit_currency)
        print("Symbol margin currency:", margin_currency)
        print("Equity:", equity)
        print("Available free margin:", free_margin)
        print("Broker trade allowed:", info.get("tradeAllowed"))
        print("Investor mode:", info.get("investorMode"))
        print("Bid:", bid)
        print("Ask:", ask)
        print("Quote time:", quote.get("time"))
        print("Contract size:", contract_size)
        print("Tick size:", tick_size)
        print("Profit tick value:", profit_tick_value)
        print("Loss tick value:", loss_tick_value)
        print("Minimum volume:", min_volume)
        print("Volume step:", volume_step)

        print("\nHYPOTHETICAL RISK COMPARISON — NOT TRADE AUTHORIZATION")

        # Ten broker ticks: one pip for standard five-digit EURUSD pricing.
        price_move = tick_size * 10 if main_values_are_valid(tick_size) else None

        if main_values_are_valid(contract_size, min_volume, price_move):
            contract_loss = price_move * contract_size * min_volume
            print("Price movement:", price_move)
            print("Illustrative volume:", min_volume)
            print("Contract-size estimate:", round(contract_loss, 6), currency)
        else:
            contract_loss = None
            print("Contract-size estimate unavailable: invalid inputs.")

        if main_values_are_valid(price_move, tick_size, loss_tick_value, min_volume):
            tick_count = price_move / tick_size
            tick_loss = tick_count * loss_tick_value * min_volume

            print("Ticks in price movement:", tick_count)
            print("Tick-value estimate:", round(tick_loss, 6), currency)

            if contract_loss is not None:
                difference = abs(contract_loss - tick_loss)
                print("Absolute difference:", round(difference, 6), currency)

                if math.isclose(
                    contract_loss,
                    tick_loss,
                    rel_tol=0.01,
                    abs_tol=0.01,
                ):
                    print(
                        "Comparison: estimates are close; "
                        "tick-value units still require independent verification."
                    )
                else:
                    print(
                        "Comparison: estimates differ; "
                        "investigate broker specifications and units."
                    )
        else:
            print("Tick-value estimate unavailable: invalid inputs.")

        print("\nHYPOTHETICAL MARGIN CHECK — NO ORDER SUBMITTED")

        if (
            valid_positive_number(ask)
            and valid_positive_number(min_volume)
            and valid_positive_number(free_margin)
        ):
            try:
                margin_order: MarginOrder = {
                    "symbol": symbol,
                    "type": "ORDER_TYPE_BUY",
                    "volume": float(min_volume),
                    "openPrice": float(ask),
                }
                margin_result = await connection.calculate_margin(margin_order)

                if isinstance(margin_result, dict):
                    required_margin = margin_result.get("margin")
                else:
                    required_margin = getattr(margin_result, "margin", None)

                if (
                    isinstance(required_margin, (int, float))
                    and not isinstance(required_margin, bool)
                    and math.isfinite(required_margin)
                    and required_margin > 0
                ):
                    print("Hypothetical volume:", min_volume)
                    print("Required margin:", required_margin, currency)
                    print("Available free margin:", free_margin)
                    if required_margin <= free_margin:
                        print("Margin check: sufficient for this hypothetical order.")
                    else:
                        print("Margin check: insufficient free margin.")
                else:
                    print("Margin check unavailable: invalid margin result.")
            except Exception as exc:
                print("Margin check unavailable:", type(exc).__name__, str(exc))
        else:
            print("Margin check skipped: invalid inputs.")

        print("\nAUTOMATIC ORDER AUTHORIZATION: DENIED")
        print("Tick-value units and monetary risk remain unverified.")
        print("No orders were submitted.")

    except BaseException as exc:
        session_exc_info = (type(exc), exc, exc.__traceback__)
        raise
    finally:
        if session_entered:
            await session.__aexit__(*session_exc_info)


if __name__ == "__main__":
    asyncio.run(inspect_risk_data())
