"""Centralized, bounded lifecycle management for MetaApi SDK sessions.

MetaApi SDK 29.1.1 closes RPC connections and the WebSocket client by
scheduling background tasks and returning immediately. This module tracks
only tasks created by SDK calls made through the session, waits for them
within a bounded timeout, and guarantees that API cleanup is attempted even
when connection cleanup fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import math
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable

from metaapi_cloud_sdk import MetaApi

logger = logging.getLogger(__name__)

_CANCEL_GRACE_SECONDS = 0.1
_CAPTURE_LOCK = threading.Lock()
_LOOP_CAPTURES: dict[asyncio.AbstractEventLoop, "_LoopTaskCapture"] = {}
_TASK_COLLECTOR: ContextVar["_TaskCollector | None"] = ContextVar(
    "metaapi_session_task_collector",
    default=None,
)


class _TaskCollector:
    __slots__ = ("tasks",)

    def __init__(self) -> None:
        self.tasks: set[asyncio.Task[Any]] = set()

    def add(self, task: asyncio.Task[Any]) -> None:
        self.tasks.add(task)


class _LoopTaskCapture:
    """Loop task factory that records tasks created in a capture context.

    The task factory is shared per loop, but the ContextVar ensures only tasks
    created by the coroutine that entered the capture context (or its SDK
    descendants) are collected. Unrelated tasks keep a default collector value
    of None and are delegated without being recorded.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.previous_factory = loop.get_task_factory()
        self.users = 0

        def factory(
            factory_loop: asyncio.AbstractEventLoop,
            coro: Any,
            **kwargs: Any,
        ) -> asyncio.Task[Any]:
            if self.previous_factory is not None:
                task = self.previous_factory(factory_loop, coro, **kwargs)
            else:
                task = asyncio.Task(coro, loop=factory_loop, **kwargs)

            collector = _TASK_COLLECTOR.get()
            if collector is not None and task.get_loop() is self.loop:
                collector.add(task)
            return task

        self.factory = factory


@contextlib.contextmanager
def _capture_created_tasks(
    loop: asyncio.AbstractEventLoop,
    collector: _TaskCollector,
):
    with _CAPTURE_LOCK:
        capture = _LOOP_CAPTURES.get(loop)
        if capture is None:
            capture = _LoopTaskCapture(loop)
            _LOOP_CAPTURES[loop] = capture
            loop.set_task_factory(capture.factory)
        capture.users += 1

    token = _TASK_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _TASK_COLLECTOR.reset(token)
        with _CAPTURE_LOCK:
            capture.users -= 1
            if capture.users == 0:
                _LOOP_CAPTURES.pop(loop, None)
                if loop.get_task_factory() is capture.factory:
                    loop.set_task_factory(capture.previous_factory)


@dataclass(frozen=True)
class CleanupOutcome:
    stage: str
    completed: bool
    timed_out: bool = False
    cancelled: bool = False
    error_type: str | None = None
    pending_tasks: int = 0


@dataclass(frozen=True)
class ShutdownReport:
    outcomes: tuple[CleanupOutcome, ...]
    pending_sdk_tasks: int = 0

    @property
    def completed(self) -> bool:
        return (
            self.pending_sdk_tasks == 0
            and all(outcome.completed for outcome in self.outcomes)
        )


@dataclass(frozen=True)
class _DrainResult:
    timed_out: bool
    pending_tasks: int
    task_error_type: str | None
    cancelled_exc: asyncio.CancelledError | None


@dataclass(frozen=True)
class _StageResult:
    outcome: CleanupOutcome
    cancelled_exc: asyncio.CancelledError | None


class MetaApiSession:
    """Owns one MetaApi SDK client and RPC connection with bounded cleanup.

    Args:
        token: MetaApi authorization token.
        account_id: Optional MetaTrader account ID to load on entry.
        close_timeout: Per-stage cleanup timeout in seconds. Connection and
            API cleanup each receive this budget so a stuck connection close
            cannot prevent API/WebSocket cleanup from being attempted.
        create_connection_on_enter: Whether to create the RPC connection during
            entry. Set to False when the caller must wait for account
            connectivity before creating the RPC connection.
    """

    def __init__(
        self,
        token: str,
        account_id: str | None = None,
        *,
        close_timeout: float = 5.0,
        create_connection_on_enter: bool = True,
    ) -> None:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A non-empty MetaApi token is required.")
        if account_id is not None and (
            not isinstance(account_id, str) or not account_id.strip()
        ):
            raise ValueError("account_id must be a non-empty string or None.")
        if (
            isinstance(close_timeout, bool)
            or not isinstance(close_timeout, (int, float))
            or not math.isfinite(close_timeout)
            or close_timeout <= 0
        ):
            raise ValueError("close_timeout must be a finite positive number.")
        if not isinstance(create_connection_on_enter, bool):
            raise ValueError("create_connection_on_enter must be a boolean.")

        self.api: Any = None
        self.account: Any = None
        self.connection: Any = None
        self.shutdown_report: ShutdownReport | None = None

        self._token = token.strip()
        self._account_id = (
            account_id.strip() if isinstance(account_id, str) else None
        )
        self._close_timeout = float(close_timeout)
        self._create_connection_on_enter = create_connection_on_enter
        self._entered = False
        self._sdk_tasks: set[asyncio.Task[Any]] = set()
        self._reported_task_errors: set[asyncio.Task[Any]] = set()

    async def __aenter__(self) -> "MetaApiSession":
        if self._entered:
            raise RuntimeError("MetaApiSession cannot be entered more than once.")

        self._entered = True
        loop = asyncio.get_running_loop()

        try:
            collector = _TaskCollector()
            try:
                with _capture_created_tasks(loop, collector):
                    self.api = MetaApi(self._token)
            finally:
                self._adopt_background_tasks(collector)

            if self._account_id is not None:
                collector = _TaskCollector()
                try:
                    with _capture_created_tasks(loop, collector):
                        self.account = (
                            await self.api.metatrader_account_api.get_account(
                                self._account_id
                            )
                        )
                finally:
                    self._adopt_background_tasks(collector)

                if self._create_connection_on_enter:
                    self.create_connection()
        except BaseException:
            try:
                await self.shutdown()
            except asyncio.CancelledError:
                pass
            raise

        return self

    def create_connection(self) -> Any:
        """Create the RPC connection for the loaded account."""
        if not self._entered:
            raise RuntimeError(
                "MetaApiSession must be entered before creating a connection."
            )
        if self.shutdown_report is not None:
            raise RuntimeError("MetaApiSession is already closed.")
        if self.account is None:
            raise RuntimeError("MetaApiSession has no loaded account.")
        if self.connection is not None:
            return self.connection

        loop = asyncio.get_running_loop()
        collector = _TaskCollector()
        try:
            with _capture_created_tasks(loop, collector):
                self.connection = self.account.get_rpc_connection()
        finally:
            self._adopt_background_tasks(collector)
        return self.connection

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            await self.shutdown()
        except asyncio.CancelledError:
            if exc_type is not None:
                return False
            raise
        return False

    async def connect(
        self,
        *,
        timeout: float | None = None,
        synchronization_timeout: float = 30.0,
    ) -> None:
        """Connect the RPC connection and wait for synchronization.

        The connection timeout and synchronization timeout are independent
        budgets. A slow connection does not consume the synchronization
        budget. Background tasks created by the SDK during connect are
        tracked for bounded cleanup when the session shuts down.
        """
        if not self._entered:
            raise RuntimeError(
                "MetaApiSession must be entered before connecting."
            )
        if self.shutdown_report is not None:
            raise RuntimeError("MetaApiSession is already closed.")
        if self.connection is None:
            raise RuntimeError("MetaApiSession has no RPC connection.")

        if timeout is not None:
            _validate_positive_timeout(timeout, "timeout")
        _validate_positive_timeout(
            synchronization_timeout, "synchronization_timeout"
        )

        loop = asyncio.get_running_loop()
        connect_deadline = (
            loop.time() + float(timeout) if timeout is not None else None
        )
        collector = _TaskCollector()

        try:
            with _capture_created_tasks(loop, collector):
                await _await_with_deadline(
                    self.connection.connect(),
                    connect_deadline,
                    "connect",
                )
                synchronization_deadline = (
                    loop.time() + float(synchronization_timeout)
                )
                await _await_with_deadline(
                    self.connection.wait_synchronized(
                        timeout_in_seconds=synchronization_timeout
                    ),
                    synchronization_deadline,
                    "wait_synchronized",
                )
        finally:
            self._adopt_background_tasks(collector)

    async def shutdown(self) -> ShutdownReport:
        """Close the RPC connection and API with bounded, best-effort cleanup.

        Cleanup failures are logged and recorded in the returned report; they
        are never raised, so an operation result or exception is preserved.
        Cancellation observed during cleanup is re-raised after both cleanup
        stages have been attempted.
        """
        if self.shutdown_report is not None:
            return self.shutdown_report

        outcomes: list[CleanupOutcome] = []
        cancelled_exc: asyncio.CancelledError | None = None

        if self.connection is not None:
            connection_result = await self._run_cleanup_stage(
                "connection",
                lambda: self.connection.close(),
            )
            outcomes.append(connection_result.outcome)
            cancelled_exc = connection_result.cancelled_exc

        if self.api is not None:
            api_result = await self._run_cleanup_stage(
                "api",
                lambda: self.api.close(),
            )
            outcomes.append(api_result.outcome)
            cancelled_exc = cancelled_exc or api_result.cancelled_exc

        background_pending, background_cancelled = (
            await self._cancel_background_tasks()
        )
        cancelled_exc = cancelled_exc or background_cancelled

        report = ShutdownReport(
            outcomes=tuple(outcomes),
            pending_sdk_tasks=(
                background_pending
                + sum(outcome.pending_tasks for outcome in outcomes)
            ),
        )
        self.shutdown_report = report

        if cancelled_exc is not None:
            raise cancelled_exc
        return report

    async def _run_cleanup_stage(
        self,
        stage: str,
        action: Callable[[], Any],
    ) -> _StageResult:
        loop = asyncio.get_running_loop()
        collector = _TaskCollector()
        started = loop.time()
        timed_out = False
        action_error: BaseException | None = None
        cancelled_exc: asyncio.CancelledError | None = None

        with _capture_created_tasks(loop, collector):
            timeout_context = asyncio.timeout(self._close_timeout)
            try:
                async with timeout_context:
                    result = action()
                    if inspect.isawaitable(result):
                        await result
            except TimeoutError as exc:
                if timeout_context.expired():
                    timed_out = True
                else:
                    action_error = exc
            except asyncio.CancelledError as exc:
                cancelled_exc = exc
            except BaseException as exc:
                action_error = exc

            elapsed = loop.time() - started
            wait_budget = (
                0.0
                if timed_out
                else max(0.0, self._close_timeout - elapsed)
            )
            drain = await self._drain_tasks(
                collector,
                wait_budget,
                stage,
            )

        timed_out = timed_out or drain.timed_out
        cancelled_exc = cancelled_exc or drain.cancelled_exc
        pending_tasks = drain.pending_tasks
        error_type = (
            type(action_error).__name__
            if action_error is not None
            else drain.task_error_type
        )

        if action_error is not None:
            logger.error(
                "MetaApi cleanup stage failed",
                extra={
                    "event": "metaapi_cleanup_stage_failed",
                    "stage": stage,
                    "error_type": type(action_error).__name__,
                },
                exc_info=(
                    type(action_error),
                    action_error,
                    action_error.__traceback__,
                ),
            )

        if timed_out:
            logger.error(
                "MetaApi cleanup timed out",
                extra={
                    "event": "metaapi_cleanup_timeout",
                    "stage": stage,
                    "timeout_seconds": self._close_timeout,
                    "pending_tasks": pending_tasks,
                },
            )

        if cancelled_exc is not None:
            logger.warning(
                "MetaApi cleanup interrupted by cancellation",
                extra={
                    "event": "metaapi_cleanup_cancelled",
                    "stage": stage,
                },
            )

        outcome = CleanupOutcome(
            stage=stage,
            completed=(
                action_error is None
                and error_type is None
                and not timed_out
                and cancelled_exc is None
                and pending_tasks == 0
            ),
            timed_out=timed_out,
            cancelled=cancelled_exc is not None,
            error_type=error_type,
            pending_tasks=pending_tasks,
        )
        return _StageResult(
            outcome=outcome,
            cancelled_exc=cancelled_exc,
        )

    async def _drain_tasks(
        self,
        collector: _TaskCollector,
        timeout: float,
        stage: str,
    ) -> _DrainResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        timed_out = False
        cancelled_exc: asyncio.CancelledError | None = None

        while True:
            pending = {
                task for task in collector.tasks if not task.done()
            }
            if not pending:
                break

            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                break

            try:
                await asyncio.wait(pending, timeout=remaining)
            except asyncio.CancelledError as exc:
                cancelled_exc = exc
                break

        pending = {
            task for task in collector.tasks if not task.done()
        }
        if pending:
            timed_out = timed_out or cancelled_exc is None
            for task in pending:
                task.cancel()
            try:
                await asyncio.wait(
                    pending,
                    timeout=_CANCEL_GRACE_SECONDS,
                )
            except asyncio.CancelledError as exc:
                cancelled_exc = cancelled_exc or exc

        task_error_type: str | None = None
        for task in collector.tasks:
            if not task.done():
                continue
            exc = self._report_task_exception(task, stage)
            if exc is not None and task_error_type is None:
                task_error_type = type(exc).__name__

        pending_tasks = sum(
            1 for task in collector.tasks if not task.done()
        )
        return _DrainResult(
            timed_out=timed_out,
            pending_tasks=pending_tasks,
            task_error_type=task_error_type,
            cancelled_exc=cancelled_exc,
        )

    async def _cancel_background_tasks(
        self,
    ) -> tuple[int, asyncio.CancelledError | None]:
        pending = {
            task for task in self._sdk_tasks if not task.done()
        }
        if not pending:
            return 0, None

        for task in pending:
            task.cancel()

        cancelled_exc: asyncio.CancelledError | None = None
        try:
            await asyncio.wait(
                pending,
                timeout=_CANCEL_GRACE_SECONDS,
            )
        except asyncio.CancelledError as exc:
            cancelled_exc = exc

        for task in pending:
            if task.done():
                self._report_task_exception(task, "background")

        remaining = sum(1 for task in pending if not task.done())
        if remaining:
            logger.error(
                "MetaApi background tasks still pending after cleanup",
                extra={
                    "event": "metaapi_cleanup_incomplete",
                    "stage": "background",
                    "pending_tasks": remaining,
                },
            )
        return remaining, cancelled_exc

    def _adopt_background_tasks(
        self,
        collector: _TaskCollector,
    ) -> None:
        for task in collector.tasks:
            if task in self._sdk_tasks:
                continue
            self._sdk_tasks.add(task)
            task.add_done_callback(self._on_background_task_done)

    def _on_background_task_done(
        self,
        task: asyncio.Task[Any],
    ) -> None:
        self._sdk_tasks.discard(task)
        self._report_task_exception(task, "background")

    def _report_task_exception(
        self,
        task: asyncio.Task[Any],
        stage: str,
    ) -> Exception | None:
        if task.cancelled():
            return None
        try:
            exc = task.exception()
        except asyncio.InvalidStateError:
            return None
        if exc is None:
            return None

        if task not in self._reported_task_errors:
            self._reported_task_errors.add(task)
            logger.error(
                "MetaApi cleanup task failed",
                extra={
                    "event": "metaapi_cleanup_task_failed",
                    "stage": stage,
                    "error_type": type(exc).__name__,
                },
                exc_info=(type(exc), exc, exc.__traceback__),
            )

        if isinstance(exc, Exception):
            return exc
        return RuntimeError(type(exc).__name__)


async def _await_with_deadline(
    awaitable: Any,
    deadline: float | None,
    operation: str,
) -> Any:
    if deadline is None:
        return await awaitable

    loop = asyncio.get_running_loop()
    remaining = deadline - loop.time()
    if remaining <= 0:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        raise TimeoutError(f"MetaApi {operation} timed out.")
    return await asyncio.wait_for(awaitable, timeout=remaining)


def _validate_positive_timeout(value: Any, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a finite positive number.")
