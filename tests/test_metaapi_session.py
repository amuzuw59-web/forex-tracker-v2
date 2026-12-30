import asyncio
import inspect
import unittest
from unittest.mock import patch

from backend.metaapi_session import MetaApiSession


class FakeConnection:
    def __init__(
        self,
        *,
        close_impl=None,
        connect_impl=None,
        wait_impl=None,
    ):
        self._close_impl = close_impl
        self._connect_impl = connect_impl
        self._wait_impl = wait_impl
        self.connect_calls = 0
        self.wait_calls = []
        self.close_calls = 0

    async def connect(self):
        self.connect_calls += 1
        if self._connect_impl is not None:
            result = self._connect_impl()
            if inspect.isawaitable(result):
                await result

    async def wait_synchronized(self, timeout_in_seconds=30):
        self.wait_calls.append(timeout_in_seconds)
        if self._wait_impl is not None:
            result = self._wait_impl(timeout_in_seconds)
            if inspect.isawaitable(result):
                await result

    async def close(self):
        self.close_calls += 1
        if self._close_impl is not None:
            result = self._close_impl()
            if inspect.isawaitable(result):
                await result


class FakeConnectionWithoutClose:
    pass


class FakeAccount:
    def __init__(self, connection):
        self._connection = connection
        self.connection_calls = 0

    def get_rpc_connection(self):
        self.connection_calls += 1
        return self._connection


class FakeAccountApi:
    def __init__(self, account):
        self._account = account
        self.requested_account_ids = []

    async def get_account(self, account_id):
        self.requested_account_ids.append(account_id)
        return self._account


class FakeApi:
    def __init__(self, account=None, *, close_impl=None):
        self._account = account
        self._close_impl = close_impl
        self.metatrader_account_api = FakeAccountApi(account)
        self.close_calls = 0

    def close(self):
        self.close_calls += 1
        if self._close_impl is not None:
            return self._close_impl()
        return None


class FakeApiWithoutClose:
    def __init__(self, account=None):
        self._account = account
        self.metatrader_account_api = FakeAccountApi(account)


class UnexpectedCleanupBaseException(BaseException):
    pass


def make_api(connection, *, api_close=None, connection_close=None):
    account = FakeAccount(connection)
    api = FakeApi(account, close_impl=api_close)
    connection._close_impl = connection_close
    return api, account, connection


class TestMetaApiSessionLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_fire_and_forget_sdk_close_tasks_are_awaited(self):
        events = []
        connection_done = asyncio.Event()
        api_done = asyncio.Event()

        def connection_close():
            async def parent_close_task():
                async def child_close_task():
                    await asyncio.sleep(0.01)
                    events.append("connection_child")
                    connection_done.set()

                await asyncio.create_task(child_close_task())
                events.append("connection_parent")

            asyncio.create_task(parent_close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0.01)
                events.append("api")
                api_done.set()

            asyncio.create_task(close_task())

        api, account, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                self.assertIs(session.api, api)
                self.assertIs(session.account, account)
                self.assertIs(session.connection, connection)
                self.assertNotIn("connection_child", events)
                self.assertNotIn("api", events)

        self.assertIn("connection_parent", events)
        self.assertIn("connection_child", events)
        self.assertIn("api", events)
        self.assertTrue(connection_done.is_set())
        self.assertTrue(api_done.is_set())
        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertTrue(report.completed)
        self.assertEqual(
            [outcome.stage for outcome in report.outcomes],
            ["connection", "api"],
        )
        self.assertTrue(all(outcome.completed for outcome in report.outcomes))
        self.assertEqual(report.pending_sdk_tasks, 0)

    async def test_connection_close_failure_preserves_result_and_attempts_api_close(self):
        api_done = asyncio.Event()

        def connection_close():
            raise RuntimeError("connection cleanup failed")

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch(
                "backend.metaapi_session.MetaApi",
                return_value=api,
            ):
                async with session:
                    result = "operation-result"

        self.assertEqual(result, "operation-result")
        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertFalse(report.completed)
        self.assertEqual(report.pending_sdk_tasks, 0)

        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertFalse(connection_outcome.completed)
        self.assertEqual(connection_outcome.error_type, "RuntimeError")
        self.assertTrue(api_outcome.completed)

        failure_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_stage_failed"
        ]
        self.assertEqual(len(failure_records), 1)
        self.assertEqual(failure_records[0].stage, "connection")
        self.assertEqual(failure_records[0].error_type, "RuntimeError")

    async def test_cleanup_failure_preserves_operation_exception(self):
        api_done = asyncio.Event()

        def connection_close():
            raise RuntimeError("connection cleanup failed")

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR"):
            with patch(
                "backend.metaapi_session.MetaApi",
                return_value=api,
            ):
                with self.assertRaisesRegex(ValueError, "operation failed"):
                    async with session:
                        raise ValueError("operation failed")

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())
        self.assertFalse(session.shutdown_report.completed)

    async def test_connection_close_base_exception_attempts_api_close_and_preserves_result(self):
        def connection_close():
            raise UnexpectedCleanupBaseException("unexpected connection close")

        api, _, connection = make_api(
            FakeConnection(),
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                async with session:
                    result = "operation-result"

        self.assertEqual(result, "operation-result")
        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertFalse(report.completed)
        self.assertEqual(report.pending_sdk_tasks, 0)
        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertFalse(connection_outcome.completed)
        self.assertEqual(
            connection_outcome.error_type,
            "UnexpectedCleanupBaseException",
        )
        self.assertTrue(api_outcome.completed)

        failure_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_stage_failed"
        ]
        self.assertEqual(len(failure_records), 1)
        self.assertEqual(
            failure_records[0].error_type,
            "UnexpectedCleanupBaseException",
        )

    async def test_connection_close_base_exception_preserves_operation_exception(self):
        def connection_close():
            raise UnexpectedCleanupBaseException("unexpected connection close")

        api, _, connection = make_api(
            FakeConnection(),
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR"):
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                with self.assertRaisesRegex(ValueError, "operation failed"):
                    async with session:
                        raise ValueError("operation failed")

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        connection_outcome = next(
            outcome
            for outcome in session.shutdown_report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome
            for outcome in session.shutdown_report.outcomes
            if outcome.stage == "api"
        )
        self.assertEqual(
            connection_outcome.error_type,
            "UnexpectedCleanupBaseException",
        )
        self.assertTrue(api_outcome.completed)

    async def test_connection_close_base_exception_preserves_body_cancellation(self):
        body_started = asyncio.Event()

        def connection_close():
            raise UnexpectedCleanupBaseException("unexpected connection close")

        api, _, connection = make_api(
            FakeConnection(),
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        async def run_session():
            async with session:
                body_started.set()
                await asyncio.Event().wait()

        with self.assertLogs("backend.metaapi_session", level="ERROR"):
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                task = asyncio.create_task(run_session())
                await body_started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        api_outcome = next(
            outcome
            for outcome in session.shutdown_report.outcomes
            if outcome.stage == "api"
        )
        self.assertTrue(api_outcome.completed)

    async def test_missing_connection_close_is_recorded_and_api_close_still_runs(self):
        api_done = asyncio.Event()

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        connection = FakeConnectionWithoutClose()
        api, _, _ = make_api(connection, api_close=api_close)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                async with session:
                    result = "operation-result"

        self.assertEqual(result, "operation-result")
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertFalse(report.completed)
        self.assertEqual(report.pending_sdk_tasks, 0)

        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertFalse(connection_outcome.completed)
        self.assertEqual(connection_outcome.error_type, "AttributeError")
        self.assertTrue(api_outcome.completed)

        failure_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_stage_failed"
        ]
        self.assertEqual(len(failure_records), 1)
        self.assertEqual(failure_records[0].stage, "connection")
        self.assertEqual(failure_records[0].error_type, "AttributeError")

    async def test_missing_api_close_is_recorded_and_preserves_result(self):
        connection = FakeConnection()
        account = FakeAccount(connection)
        api = FakeApiWithoutClose(account)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                async with session:
                    result = "operation-result"

        self.assertEqual(result, "operation-result")
        self.assertEqual(connection.close_calls, 1)

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertFalse(report.completed)
        self.assertEqual(report.pending_sdk_tasks, 0)

        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertTrue(connection_outcome.completed)
        self.assertFalse(api_outcome.completed)
        self.assertEqual(api_outcome.error_type, "AttributeError")

        failure_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_stage_failed"
        ]
        self.assertEqual(len(failure_records), 1)
        self.assertEqual(failure_records[0].stage, "api")
        self.assertEqual(failure_records[0].error_type, "AttributeError")

    async def test_non_callable_connection_close_is_recorded_and_api_close_still_runs(self):
        api_done = asyncio.Event()

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        connection = FakeConnection()
        api, _, _ = make_api(connection, api_close=api_close)
        connection.close = None
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                async with session:
                    result = "operation-result"

        self.assertEqual(result, "operation-result")
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertFalse(report.completed)
        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertFalse(connection_outcome.completed)
        self.assertEqual(connection_outcome.error_type, "TypeError")
        self.assertTrue(api_outcome.completed)

        failure_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_stage_failed"
        ]
        self.assertEqual(len(failure_records), 1)
        self.assertEqual(failure_records[0].stage, "connection")
        self.assertEqual(failure_records[0].error_type, "TypeError")

    async def test_connection_cleanup_timeout_is_bounded_and_reported(self):
        connection_task = {}
        api_done = asyncio.Event()

        def connection_close():
            async def close_task():
                connection_task["task"] = asyncio.current_task()
                await asyncio.Event().wait()

            asyncio.create_task(close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.05,
        )
        loop = asyncio.get_running_loop()
        started = loop.time()

        with self.assertLogs("backend.metaapi_session", level="ERROR") as logs:
            with patch(
                "backend.metaapi_session.MetaApi",
                return_value=api,
            ):
                async with session:
                    result = "operation-result"

        elapsed = loop.time() - started
        self.assertEqual(result, "operation-result")
        self.assertGreaterEqual(elapsed, 0.04)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertFalse(report.completed)
        self.assertEqual(report.pending_sdk_tasks, 0)

        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertTrue(connection_outcome.timed_out)
        self.assertFalse(connection_outcome.completed)
        self.assertTrue(api_outcome.completed)
        self.assertTrue(connection_task["task"].cancelled())

        timeout_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_timeout"
        ]
        self.assertEqual(len(timeout_records), 1)
        self.assertEqual(timeout_records[0].stage, "connection")
        self.assertEqual(timeout_records[0].timeout_seconds, 0.05)
        self.assertEqual(timeout_records[0].pending_tasks, 0)

    async def test_cancellation_during_body_still_runs_cleanup(self):
        connection_done = asyncio.Event()
        api_done = asyncio.Event()
        body_started = asyncio.Event()

        def connection_close():
            async def close_task():
                await asyncio.sleep(0)
                connection_done.set()

            asyncio.create_task(close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        async def run_session():
            async with session:
                body_started.set()
                await asyncio.Event().wait()

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            task = asyncio.create_task(run_session())
            await body_started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(connection_done.is_set())
        self.assertTrue(api_done.is_set())
        self.assertIsNotNone(session.shutdown_report)
        self.assertTrue(session.shutdown_report.completed)

    async def test_cancellation_during_cleanup_still_attempts_api_close(self):
        connection_started = asyncio.Event()
        api_done = asyncio.Event()

        def connection_close():
            async def close_task():
                connection_started.set()
                await asyncio.Event().wait()

            asyncio.create_task(close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        async def run_session():
            async with session:
                return "operation-result"

        with self.assertLogs(
            "backend.metaapi_session",
            level="WARNING",
        ) as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                task = asyncio.create_task(run_session())
                await connection_started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertEqual(report.pending_sdk_tasks, 0)
        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertTrue(connection_outcome.cancelled)
        self.assertFalse(connection_outcome.completed)
        self.assertTrue(api_outcome.completed)

        cancelled_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_cancelled"
        ]
        self.assertEqual(len(cancelled_records), 1)
        self.assertEqual(cancelled_records[0].stage, "connection")

    async def test_cleanup_cancellation_preserves_operation_exception(self):
        connection_started = asyncio.Event()
        api_done = asyncio.Event()

        def connection_close():
            async def close_task():
                connection_started.set()
                await asyncio.Event().wait()

            asyncio.create_task(close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        async def run_session():
            async with session:
                raise ValueError("operation failed")

        with self.assertLogs(
            "backend.metaapi_session",
            level="WARNING",
        ) as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                task = asyncio.create_task(run_session())
                await connection_started.wait()
                task.cancel()
                with self.assertRaisesRegex(ValueError, "operation failed"):
                    await task

        self.assertFalse(task.cancelled())
        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertEqual(report.pending_sdk_tasks, 0)
        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertTrue(connection_outcome.cancelled)
        self.assertFalse(connection_outcome.completed)
        self.assertTrue(api_outcome.completed)

        cancelled_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_cancelled"
        ]
        self.assertEqual(len(cancelled_records), 1)
        self.assertEqual(cancelled_records[0].stage, "connection")

    async def test_cleanup_cancellation_after_success_propagates_cancelled_error(self):
        connection_started = asyncio.Event()
        api_done = asyncio.Event()

        def connection_close():
            async def close_task():
                connection_started.set()
                await asyncio.Event().wait()

            asyncio.create_task(close_task())

        def api_close():
            async def close_task():
                await asyncio.sleep(0)
                api_done.set()

            asyncio.create_task(close_task())

        api, _, connection = make_api(
            FakeConnection(),
            api_close=api_close,
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        async def run_session():
            async with session:
                return "operation-result"

        with self.assertLogs(
            "backend.metaapi_session",
            level="WARNING",
        ) as logs:
            with patch("backend.metaapi_session.MetaApi", return_value=api):
                task = asyncio.create_task(run_session())
                await connection_started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(api_done.is_set())

        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertEqual(report.pending_sdk_tasks, 0)
        connection_outcome = next(
            outcome
            for outcome in report.outcomes
            if outcome.stage == "connection"
        )
        api_outcome = next(
            outcome for outcome in report.outcomes if outcome.stage == "api"
        )
        self.assertTrue(connection_outcome.cancelled)
        self.assertFalse(connection_outcome.completed)
        self.assertTrue(api_outcome.completed)

        cancelled_records = [
            record
            for record in logs.records
            if getattr(record, "event", None)
            == "metaapi_cleanup_cancelled"
        ]
        self.assertEqual(len(cancelled_records), 1)
        self.assertEqual(cancelled_records[0].stage, "connection")

    async def test_unrelated_asyncio_task_is_not_captured_or_cancelled(self):
        connection_started = asyncio.Event()
        allow_connection_close = asyncio.Event()

        def connection_close():
            async def close_task():
                connection_started.set()
                await allow_connection_close.wait()

            asyncio.create_task(close_task())

        api, _, _ = make_api(
            FakeConnection(),
            connection_close=connection_close,
        )
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )
        unrelated_task = None

        async def run_session():
            async with session:
                return "operation-result"

        try:
            with patch(
                "backend.metaapi_session.MetaApi",
                return_value=api,
            ):
                task = asyncio.create_task(run_session())
                await connection_started.wait()
                unrelated_task = asyncio.create_task(asyncio.sleep(30))
                allow_connection_close.set()
                result = await task

            self.assertEqual(result, "operation-result")
            self.assertFalse(unrelated_task.done())
            self.assertFalse(unrelated_task.cancelled())
            report = session.shutdown_report
            self.assertIsNotNone(report)
            self.assertTrue(report.completed)
            self.assertEqual(report.pending_sdk_tasks, 0)
        finally:
            if unrelated_task is not None and not unrelated_task.done():
                unrelated_task.cancel()
                try:
                    await unrelated_task
                except asyncio.CancelledError:
                    pass

    async def test_connect_tracks_sdk_background_tasks_for_shutdown(self):
        background_started = asyncio.Event()
        background_finished = asyncio.Event()

        def connect():
            async def background_task():
                background_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    background_finished.set()

            asyncio.create_task(background_task())

        connection = FakeConnection(connect_impl=connect)
        api, _, _ = make_api(connection)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                await session.connect(
                    timeout=0.5,
                    synchronization_timeout=12,
                )
                await background_started.wait()
                self.assertFalse(background_finished.is_set())

        self.assertEqual(connection.connect_calls, 1)
        self.assertEqual(connection.wait_calls, [12])
        self.assertTrue(background_finished.is_set())
        self.assertTrue(session.shutdown_report.completed)
        self.assertEqual(session.shutdown_report.pending_sdk_tasks, 0)

    async def test_connect_timeout_is_bounded(self):
        async def never_connect():
            await asyncio.Event().wait()

        connection = FakeConnection(connect_impl=never_connect)
        api, _, _ = make_api(connection)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )
        loop = asyncio.get_running_loop()

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                started = loop.time()
                with self.assertRaises(TimeoutError):
                    await session.connect(
                        timeout=0.05,
                        synchronization_timeout=12,
                    )
                elapsed = loop.time() - started

        self.assertGreaterEqual(elapsed, 0.04)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(connection.connect_calls, 1)
        self.assertEqual(connection.wait_calls, [])
        self.assertTrue(session.shutdown_report.completed)

    async def test_slow_connection_does_not_consume_synchronization_timeout_budget(self):
        async def slow_connect():
            await asyncio.sleep(0.2)

        async def slow_synchronization(timeout_in_seconds):
            await asyncio.sleep(0.25)

        connection = FakeConnection(
            connect_impl=slow_connect,
            wait_impl=slow_synchronization,
        )
        api, _, _ = make_api(connection)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )
        loop = asyncio.get_running_loop()

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                started = loop.time()
                await session.connect(
                    timeout=0.4,
                    synchronization_timeout=0.4,
                )
                elapsed = loop.time() - started

        self.assertGreaterEqual(elapsed, 0.4)
        self.assertLess(elapsed, 1.5)
        self.assertEqual(connection.connect_calls, 1)
        self.assertEqual(connection.wait_calls, [0.4])
        self.assertTrue(session.shutdown_report.completed)

    async def test_slow_connection_does_not_shorten_synchronization_timeout(self):
        synchronization_started = {}

        async def slow_connect():
            await asyncio.sleep(0.35)

        async def blocking_synchronization(timeout_in_seconds):
            synchronization_started["at"] = loop.time()
            await asyncio.Event().wait()

        connection = FakeConnection(
            connect_impl=slow_connect,
            wait_impl=blocking_synchronization,
        )
        api, _, _ = make_api(connection)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )
        loop = asyncio.get_running_loop()

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                with self.assertRaises(TimeoutError):
                    await session.connect(
                        timeout=0.5,
                        synchronization_timeout=0.25,
                    )
                synchronization_elapsed = (
                    loop.time() - synchronization_started["at"]
                )

        self.assertGreaterEqual(synchronization_elapsed, 0.2)
        self.assertLess(synchronization_elapsed, 0.5)
        self.assertEqual(connection.connect_calls, 1)
        self.assertEqual(connection.wait_calls, [0.25])

    async def test_outer_wait_for_aenter_timeout_runs_cleanup(self):
        async def blocked_get_account(account_id):
            await asyncio.Event().wait()

        api, account, _ = make_api(FakeConnection())
        api.metatrader_account_api.get_account = blocked_get_account
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
        )
        loop = asyncio.get_running_loop()

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            started = loop.time()
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(session.__aenter__(), timeout=0.05)
            elapsed = loop.time() - started

        self.assertGreaterEqual(elapsed, 0.04)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(api.close_calls, 1)
        self.assertIsNone(session.account)
        self.assertIsNone(session.connection)
        report = session.shutdown_report
        self.assertIsNotNone(report)
        self.assertTrue(report.completed)
        self.assertEqual(
            [outcome.stage for outcome in report.outcomes],
            ["api"],
        )

    async def test_deferred_connection_creation_after_entry(self):
        connection = FakeConnection()
        api, account, connection = make_api(connection)
        session = MetaApiSession(
            "test-token",
            "test-account",
            close_timeout=0.5,
            create_connection_on_enter=False,
        )

        with patch("backend.metaapi_session.MetaApi", return_value=api):
            async with session:
                self.assertIsNone(session.connection)
                self.assertEqual(account.connection_calls, 0)

                created = session.create_connection()
                self.assertIs(created, connection)
                self.assertIs(session.connection, connection)
                self.assertEqual(account.connection_calls, 1)

                self.assertIs(session.create_connection(), connection)
                self.assertEqual(account.connection_calls, 1)

                await session.connect(
                    timeout=0.5,
                    synchronization_timeout=0.5,
                )

        self.assertEqual(connection.close_calls, 1)
        self.assertEqual(api.close_calls, 1)
        self.assertTrue(session.shutdown_report.completed)


if __name__ == "__main__":
    unittest.main()
