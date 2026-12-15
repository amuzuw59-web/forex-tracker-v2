import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from backend.submission_boundary import submit_signal_once


class TestSubmissionBoundary(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.reservation_patcher = patch(
            "backend.submission_boundary.reserve_order_signal",
            return_value=True,
        )
        self.reserve_signal = self.reservation_patcher.start()
        self.addCleanup(self.reservation_patcher.stop)
        self.candle_time = datetime.now(timezone.utc).isoformat()

        self.connection = unittest.mock.Mock()
        self.connection.create_market_buy_order = AsyncMock()
        self.connection.create_market_sell_order = AsyncMock()
        self.connection.get_positions = AsyncMock(return_value=[])
        self.connection.get_orders = AsyncMock(return_value=[])
        self.connection.get_history_orders_by_ticket = AsyncMock()
        self.connection.get_deals_by_position = AsyncMock()

        self.args = {
            "symbol": "XAUUSD",
            "timeframe": "5m",
            "candle_time": self.candle_time,
            "side": "BUY",
            "volume": 0.01,
            "stop_loss": 2600.0,
            "take_profit": 2800.0,
        }

    async def test_reservation_failure_blocks_broker_submission(self):
        self.reserve_signal.side_effect = RuntimeError("database unavailable")

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["submission_attempted"])
        self.assertFalse(result["submission_may_have_reached_broker"])
        self.assertFalse(result["automatic_retry"])
        self.connection.create_market_buy_order.assert_not_awaited()
        self.connection.create_market_sell_order.assert_not_awaited()

    async def test_duplicate_signal_is_not_submitted_twice(self):
        self.reserve_signal.side_effect = [True, False]
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10009,
            "stringCode": "TRADE_RETCODE_DONE",
            "orderId": "order-1",
            "positionId": "position-1",
        }
        self.connection.get_positions.return_value = [
            {"id": "position-1"}
        ]

        first = await submit_signal_once(
            self.connection, **self.args
        )
        second = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(first["status"], "verified_position")
        self.assertEqual(second["status"], "blocked")
        self.connection.create_market_buy_order.assert_awaited_once()

    async def test_submission_exception_is_uncertain_and_not_retried(self):
        self.reserve_signal.side_effect = [True, False]
        self.connection.create_market_buy_order.side_effect = TimeoutError()

        first = await submit_signal_once(
            self.connection, **self.args
        )
        second = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(first["status"], "uncertain")
        self.assertFalse(first["automatic_retry"])
        self.assertEqual(second["status"], "blocked")
        self.connection.create_market_buy_order.assert_awaited_once()

    async def test_rejected_response_is_not_retried(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10006,
            "stringCode": "TRADE_RETCODE_REJECT",
            "message": "Rejected by broker",
        }

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "rejected")
        self.assertFalse(result["automatic_retry"])
        self.connection.get_positions.assert_not_awaited()
        self.connection.get_orders.assert_not_awaited()

    async def test_success_response_without_matching_state_is_uncertain(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10009,
            "stringCode": "TRADE_RETCODE_DONE",
            "orderId": "order-1",
            "positionId": "position-1",
        }

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(result["automatic_retry"])

    async def test_partial_fill_is_reconciled_without_retry(self):
        self.reserve_signal.side_effect = [True, False]
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10010,
            "stringCode": "TRADE_RETCODE_DONE_PARTIAL",
            "orderId": "partial-order-1",
            "positionId": "partial-position-1",
        }
        self.connection.get_positions.return_value = [
            {"id": "partial-position-1"}
        ]
        self.connection.get_orders.return_value = [
            {"id": "partial-order-1"}
        ]
        self.connection.get_history_orders_by_ticket.return_value = {
            "synchronizing": False,
            "historyOrders": [{
                "id": "partial-order-1",
                "symbol": "XAUUSD",
                "positionId": "partial-position-1",
                "volume": 0.01,
                "currentVolume": 0.006,
            }],
        }
        self.connection.get_deals_by_position.return_value = {
            "synchronizing": False,
            "deals": [{
                "orderId": "partial-order-1",
                "positionId": "partial-position-1",
                "symbol": "XAUUSD",
                "entryType": "DEAL_ENTRY_IN",
                "type": "DEAL_TYPE_BUY",
                "volume": 0.004,
            }],
        }

        first = await submit_signal_once(self.connection, **self.args)
        second = await submit_signal_once(self.connection, **self.args)

        self.assertEqual(first["status"], "partial_fill")
        self.assertTrue(first["quantity_reconciled"])
        self.assertEqual(first["requested_volume"], 0.01)
        self.assertAlmostEqual(first["filled_volume"], 0.004)
        self.assertAlmostEqual(first["remaining_volume"], 0.006)
        self.assertAlmostEqual(first["historical_deal_volume"], 0.004)
        self.assertTrue(first["broker_state_verified"])
        self.assertTrue(first["open_position_verified"])
        self.assertTrue(first["order_verified"])
        self.assertTrue(first["submission_attempted"])
        self.assertTrue(first["submission_may_have_reached_broker"])
        self.assertFalse(first["automatic_retry"])

        self.assertEqual(second["status"], "blocked")
        self.assertFalse(second["submission_attempted"])
        self.assertFalse(second["submission_may_have_reached_broker"])
        self.connection.create_market_buy_order.assert_awaited_once()
        self.connection.get_history_orders_by_ticket.assert_awaited_once_with(
            "partial-order-1"
        )
        self.connection.get_deals_by_position.assert_awaited_once_with(
            "partial-position-1"
        )

    async def test_partial_fill_deal_volume_mismatch_fails_closed(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10010,
            "stringCode": "TRADE_RETCODE_DONE_PARTIAL",
            "orderId": "partial-order-mismatch",
            "positionId": "partial-position-mismatch",
        }
        self.connection.get_positions.return_value = [
            {"id": "partial-position-mismatch"}
        ]
        self.connection.get_history_orders_by_ticket.return_value = {
            "synchronizing": False,
            "historyOrders": [{
                "id": "partial-order-mismatch",
                "symbol": "XAUUSD",
                "positionId": "partial-position-mismatch",
                "volume": 0.01,
                "currentVolume": 0.006,
            }],
        }
        self.connection.get_deals_by_position.return_value = {
            "synchronizing": False,
            "deals": [{
                "orderId": "partial-order-mismatch",
                "positionId": "partial-position-mismatch",
                "symbol": "XAUUSD",
                "entryType": "DEAL_ENTRY_IN",
                "type": "DEAL_TYPE_BUY",
                "volume": 0.003,
            }],
        }

        result = await submit_signal_once(self.connection, **self.args)

        self.assertEqual(result["status"], "partial_fill")
        self.assertFalse(result["quantity_reconciled"])
        self.assertFalse(result["broker_state_verified"])
        self.assertAlmostEqual(result["reported_filled_volume"], 0.004)
        self.assertAlmostEqual(result["historical_deal_volume"], 0.003)
        self.assertFalse(result["automatic_retry"])
        self.assertTrue(result["submission_attempted"])
        self.connection.create_market_buy_order.assert_awaited_once()

    async def test_partial_fill_verification_failure_keeps_partial_status(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10010,
            "stringCode": "TRADE_RETCODE_DONE_PARTIAL",
            "orderId": "partial-order-2",
            "positionId": "partial-position-2",
        }
        self.connection.get_positions.side_effect = TimeoutError()

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "partial_fill")
        self.assertFalse(result["broker_state_verified"])
        self.assertFalse(result["open_position_verified"])
        self.assertFalse(result["order_verified"])
        self.assertTrue(result["submission_attempted"])
        self.assertTrue(result["submission_may_have_reached_broker"])
        self.assertFalse(result["automatic_retry"])
        self.connection.create_market_buy_order.assert_awaited_once()
        self.connection.get_positions.assert_awaited_once()
        self.connection.get_orders.assert_not_awaited()

    async def test_sell_signal_uses_sell_method(self):
        self.connection.create_market_sell_order.return_value = {
            "numericCode": 10009,
            "stringCode": "TRADE_RETCODE_DONE",
            "orderId": "order-2",
            "positionId": "position-2",
        }
        self.connection.get_positions.return_value = [
            {"id": "position-2"}
        ]

        args = {**self.args, "side": "SELL"}
        result = await submit_signal_once(
            self.connection, **args
        )

        self.assertEqual(result["status"], "verified_position")
        self.connection.create_market_sell_order.assert_awaited_once()
        self.connection.create_market_buy_order.assert_not_awaited()



    async def test_verification_failure_is_uncertain_and_not_retried(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10009,
            "stringCode": "TRADE_RETCODE_DONE",
            "orderId": "order-verify-fail",
            "positionId": "position-verify-fail",
        }
        self.connection.get_positions.side_effect = TimeoutError()

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(result["automatic_retry"])
        self.connection.create_market_buy_order.assert_awaited_once()

    async def test_matching_order_without_position_is_verified_order(self):
        self.connection.create_market_buy_order.return_value = {
            "numericCode": 10008,
            "stringCode": "TRADE_RETCODE_PLACED",
            "orderId": "pending-order-1",
            "positionId": None,
        }
        self.connection.get_orders.return_value = [
            {"id": "pending-order-1"}
        ]

        result = await submit_signal_once(
            self.connection, **self.args
        )

        self.assertEqual(result["status"], "verified_order")
        self.assertFalse(result["automatic_retry"])
        self.connection.create_market_buy_order.assert_awaited_once()

if __name__ == "__main__":
    unittest.main()
