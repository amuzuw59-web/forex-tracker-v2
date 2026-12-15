"""Conservative, duplicate-protected MetaApi order-submission boundary."""

from decimal import Decimal, InvalidOperation

from .order_reservation_store import reserve_order_signal
from .trade_response import validate_trade_response


def _field(item, name):
    """Read a field from either a dictionary or an SDK model object."""
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


async def _reconcile_partial_fill(
    connection, *, order_id, position_id, symbol, side, requested_volume
):
    """Verify partial-fill quantities against synchronized broker history."""
    failed = {
        "quantity_reconciled": False,
        "quantity_reconciliation_reason": "Historical quantities are unverified.",
    }

    try:
        if not order_id:
            return {**failed, "quantity_reconciliation_reason": "Broker order ID is missing."}

        history = await connection.get_history_orders_by_ticket(str(order_id))
        if _field(history, "synchronizing") is not False:
            return {**failed, "quantity_reconciliation_reason": "Order history is still synchronizing or has no sync status."}

        history_orders = _field(history, "historyOrders")
        if not isinstance(history_orders, (list, tuple)):
            return {**failed, "quantity_reconciliation_reason": "Historical order list is invalid."}

        matches = [
            item for item in history_orders
            if str(_field(item, "id")) == str(order_id)
        ]
        if len(matches) != 1:
            return {**failed, "quantity_reconciliation_reason": "Historical order is missing or ambiguous."}

        order = matches[0]
        if _field(order, "symbol") != symbol:
            return {**failed, "quantity_reconciliation_reason": "Historical order symbol does not match."}

        history_position_id = _field(order, "positionId")
        if position_id and history_position_id and str(position_id) != str(history_position_id):
            return {**failed, "quantity_reconciliation_reason": "Position IDs do not match."}
        position_id = position_id or history_position_id
        if not position_id:
            return {**failed, "quantity_reconciliation_reason": "Historical order has no position ID."}

        try:
            requested = Decimal(str(_field(order, "volume")))
            remaining = Decimal(str(_field(order, "currentVolume")))
            submitted = Decimal(str(requested_volume))
        except (InvalidOperation, TypeError, ValueError):
            return {**failed, "quantity_reconciliation_reason": "Historical order quantities are invalid."}

        if not all(value.is_finite() for value in (requested, remaining, submitted)):
            return {**failed, "quantity_reconciliation_reason": "Historical order quantities are not finite."}
        if requested <= 0 or remaining <= 0 or remaining >= requested:
            return {**failed, "quantity_reconciliation_reason": "Historical order does not confirm a positive partial fill."}
        if abs(requested - submitted) > Decimal("0.00000001"):
            return {**failed, "quantity_reconciliation_reason": "Historical requested volume differs from submitted volume."}

        filled = requested - remaining

        deal_result = await connection.get_deals_by_position(str(position_id))
        if _field(deal_result, "synchronizing") is not False:
            return {**failed, "quantity_reconciliation_reason": "Deal history is still synchronizing or has no sync status."}

        deals = _field(deal_result, "deals")
        if not isinstance(deals, (list, tuple)):
            return {**failed, "quantity_reconciliation_reason": "Historical deal list is invalid."}

        expected_type = "DEAL_TYPE_BUY" if side == "BUY" else "DEAL_TYPE_SELL"
        matching_deals = [
            deal for deal in deals
            if str(_field(deal, "orderId")) == str(order_id)
        ]
        if not matching_deals:
            return {**failed, "quantity_reconciliation_reason": "No historical deals match the order ID."}

        deal_total = Decimal("0")
        for deal in matching_deals:
            if (
                str(_field(deal, "positionId")) != str(position_id)
                or _field(deal, "symbol") != symbol
                or _field(deal, "entryType") != "DEAL_ENTRY_IN"
                or _field(deal, "type") != expected_type
            ):
                return {**failed, "quantity_reconciliation_reason": "A matching deal has inconsistent position, symbol, side, or entry type."}
            try:
                deal_volume = Decimal(str(_field(deal, "volume")))
            except (InvalidOperation, TypeError, ValueError):
                return {**failed, "quantity_reconciliation_reason": "A matching deal has an invalid volume."}
            if not deal_volume.is_finite() or deal_volume <= 0:
                return {**failed, "quantity_reconciliation_reason": "A matching deal volume is not positive and finite."}
            deal_total += deal_volume

        if abs(deal_total - filled) > Decimal("0.00000001"):
            return {
                **failed,
                "quantity_reconciliation_reason": "Historical deal total does not match requested minus remaining volume.",
                "reported_filled_volume": float(filled),
                "historical_deal_volume": float(deal_total),
                "remaining_volume": float(remaining),
            }

        return {
            "quantity_reconciled": True,
            "quantity_reconciliation_reason": "Historical order quantities match the synchronized opening-deal total.",
            "requested_volume": float(requested),
            "filled_volume": float(filled),
            "remaining_volume": float(remaining),
            "historical_deal_volume": float(deal_total),
            "position_id": str(position_id),
        }
    except Exception as exc:
        return {
            **failed,
            "quantity_reconciliation_reason": f"Historical reconciliation failed: {type(exc).__name__}.",
        }


async def submit_signal_once(
    connection,
    *,
    symbol,
    timeframe,
    candle_time,
    side,
    volume,
    stop_loss,
    take_profit,
):
    """Submit at most once per normalized candle identity.

    An uncertain submission remains reserved. This function never retries.
    """

    if side not in ("BUY", "SELL"):
        return {
            "status": "blocked",
            "reason": "Invalid order side.",
            "submission_attempted": False,
            "submission_may_have_reached_broker": False,
            "automatic_retry": False,
        }

    try:
        reserved = reserve_order_signal(
            symbol,
            timeframe,
            candle_time,
        )
    except Exception as exc:
        return {
            "status": "blocked",
            "reason": f"Signal reservation failed: {type(exc).__name__}",
            "submission_attempted": False,
            "submission_may_have_reached_broker": False,
            "automatic_retry": False,
        }

    if not reserved:
        return {
            "status": "blocked",
            "reason": "Duplicate signal; submission was not attempted.",
            "submission_attempted": False,
            "submission_may_have_reached_broker": False,
            "automatic_retry": False,
        }

    try:
        if side == "BUY":
            response = await connection.create_market_buy_order(
                symbol,
                volume,
                stop_loss=stop_loss,
                take_profit=take_profit,
            )
        else:
            response = await connection.create_market_sell_order(
                symbol,
                volume,
                stop_loss=stop_loss,
                take_profit=take_profit,
            )
    except Exception as exc:
        # The request may have reached the broker before the exception.
        # Keep the reservation and do not retry automatically.
        return {
            "status": "uncertain",
            "reason": (
                "Submission raised an exception; broker state must be "
                f"checked manually. Error type: {type(exc).__name__}."
            ),
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    classification = validate_trade_response(response)

    if classification["status"] not in ("response_success", "partial_fill"):
        return {
            **classification,
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    partial_fill = classification["status"] == "partial_fill"

    order_id = classification.get("order_id")
    position_id = classification.get("position_id")

    try:
        positions = await connection.get_positions()
        orders = await connection.get_orders()
    except Exception as exc:
        if partial_fill:
            result = dict(classification)
        else:
            result = {
                "status": "uncertain",
                "reason": (
                    "Broker response was received, but order/position "
                    f"verification failed: {type(exc).__name__}."
                ),
                "order_id": order_id,
                "position_id": position_id,
            }

        return {
            **result,
            "broker_state_verified": False,
            "open_position_verified": False,
            "order_verified": False,
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    position_found = bool(position_id) and any(
        str(_field(item, "id")) == str(position_id)
        for item in positions
    )

    order_found = bool(order_id) and any(
        str(_field(item, "id")) == str(order_id)
        for item in orders
    )

    if partial_fill:
        reconciliation = await _reconcile_partial_fill(
            connection,
            order_id=order_id,
            position_id=position_id,
            symbol=symbol,
            side=side,
            requested_volume=volume,
        )
        quantity_reconciled = reconciliation["quantity_reconciled"]
        return {
            **classification,
            **reconciliation,
            "broker_state_verified": (
                bool(position_found or order_found) and quantity_reconciled
            ),
            "open_position_verified": position_found,
            "order_verified": order_found,
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    if position_found:
        return {
            "status": "verified_position",
            "order_id": order_id,
            "position_id": position_id,
            "broker_state_verified": True,
            "open_position_verified": True,
            "order_verified": order_found,
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    if order_found:
        return {
            "status": "verified_order",
            "order_id": order_id,
            "position_id": position_id,
            "broker_state_verified": True,
            "open_position_verified": False,
            "order_verified": True,
            "submission_attempted": True,
            "submission_may_have_reached_broker": True,
            "automatic_retry": False,
        }

    return {
        "status": "uncertain",
        "reason": (
            "Broker response indicated success, but the matching order "
            "or position was not found. Do not retry automatically."
        ),
        "order_id": order_id,
        "position_id": position_id,
        "broker_state_verified": False,
        "open_position_verified": False,
        "order_verified": False,
        "submission_attempted": True,
        "submission_may_have_reached_broker": True,
        "automatic_retry": False,
    }
