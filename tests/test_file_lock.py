import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend import file_lock as file_lock_module
from backend.account_execution_lock import (
    acquire_account_execution_lock,
    release_account_execution_lock,
)
from backend.file_lock import lock_exclusive, unlock
from backend.order_guard import reserve_signal

REPO_ROOT = Path(__file__).resolve().parents[1]


LOCK_HOLDER_SCRIPT = """
import sys
import time
from pathlib import Path
from backend.file_lock import lock_exclusive

lock_path, ready_path, release_path = map(Path, sys.argv[1:4])
with lock_path.open("a", encoding="utf-8") as lock_file:
    lock_exclusive(lock_file)
    ready_path.write_text("locked", encoding="utf-8")
    deadline = time.monotonic() + 60
    while not release_path.exists():
        if time.monotonic() > deadline:
            raise SystemExit("release timeout")
        time.sleep(0.01)
"""


HOLD_FOREVER_SCRIPT = """
import sys
import time
from pathlib import Path
from backend.file_lock import lock_exclusive

lock_path, ready_path = map(Path, sys.argv[1:3])
with lock_path.open("a", encoding="utf-8") as lock_file:
    lock_exclusive(lock_file)
    ready_path.write_text("locked", encoding="utf-8")
    time.sleep(300)
"""


RESERVE_SCRIPT = """
import json
import sys
import time
from pathlib import Path
from backend.order_guard import reserve_signal

state_path, ready_path, go_path = map(Path, sys.argv[1:4])
ready_path.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 30
while not go_path.exists():
    if time.monotonic() > deadline:
        raise SystemExit("go timeout")
    time.sleep(0.005)
results = [
    reserve_signal("XAUUSD", "5m", "cross-process-candle", state_path)
    for _ in range(15)
]
print(json.dumps(results))
"""


ACCOUNT_LOCK_HOLDER_SCRIPT = """
import asyncio
import sys
import time
from pathlib import Path
from backend.account_execution_lock import (
    acquire_account_execution_lock,
    release_account_execution_lock,
)

account_id = sys.argv[1]
ready_path = Path(sys.argv[2])
release_path = Path(sys.argv[3])

async def main():
    lock = await acquire_account_execution_lock(account_id)
    try:
        ready_path.write_text("locked", encoding="utf-8")
        deadline = time.monotonic() + 60
        while not release_path.exists():
            if time.monotonic() > deadline:
                raise SystemExit("release timeout")
            await asyncio.sleep(0.01)
    finally:
        await release_account_execution_lock(lock)

asyncio.run(main())
"""


class _LockAttempt:
    def __init__(self, path):
        self.path = path
        self.file = None
        self.error = None
        self._finished = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            file_obj = self.path.open("a", encoding="utf-8")
            try:
                lock_exclusive(file_obj)
            except BaseException:
                file_obj.close()
                raise
            self.file = file_obj
        except BaseException as exc:
            self.error = exc
        finally:
            self._finished.set()

    def wait(self, timeout):
        return self._finished.wait(timeout)

    def close(self, timeout=5.0):
        self._finished.wait(timeout)
        self.thread.join(timeout)
        file_obj = self.file
        self.file = None
        if file_obj is not None:
            try:
                unlock(file_obj)
            finally:
                file_obj.close()
        return not self.thread.is_alive()


def _start_child(script, *args):
    return subprocess.Popen(
        [sys.executable, "-c", script, *[str(arg) for arg in args]],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _cleanup_child(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None and not stream.closed:
            stream.close()


def _wait_for_file(path, proc=None, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.01)
    return False


class TestExclusiveFileLock(unittest.TestCase):
    def test_second_thread_blocks_until_first_thread_unlocks(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            holder = lock_path.open("a", encoding="utf-8")
            attempt = None
            try:
                lock_exclusive(holder)
                attempt = _LockAttempt(lock_path)
                self.assertFalse(
                    attempt.wait(0.3),
                    "Lock should not be acquired while another thread holds it.",
                )
                unlock(holder)
                holder.close()
                holder = None
                self.assertTrue(
                    attempt.wait(5),
                    "Waiting thread did not acquire lock after unlock.",
                )
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
                attempt = None
            finally:
                if holder is not None:
                    try:
                        unlock(holder)
                    finally:
                        holder.close()
                if attempt is not None:
                    attempt.close(5)

    def test_different_lock_paths_do_not_block_each_other(self):
        with TemporaryDirectory() as directory:
            first_path = Path(directory) / "first.lock"
            second_path = Path(directory) / "second.lock"
            holder = first_path.open("a", encoding="utf-8")
            attempt = None
            try:
                lock_exclusive(holder)
                attempt = _LockAttempt(second_path)
                self.assertTrue(
                    attempt.wait(5),
                    "Independent lock files must not block each other.",
                )
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
                attempt = None
            finally:
                if attempt is not None:
                    attempt.close(5)
                try:
                    unlock(holder)
                finally:
                    holder.close()

    def test_concurrent_threads_serialize_critical_sections(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            state_path = Path(directory) / "state.txt"
            state_path.write_text("0", encoding="utf-8")
            guard = threading.Lock()
            active = 0
            max_active = 0
            errors = []
            barrier = threading.Barrier(6)

            def worker():
                nonlocal active, max_active
                try:
                    barrier.wait(timeout=5)
                    for _ in range(10):
                        with lock_path.open("a", encoding="utf-8") as lock_file:
                            lock_exclusive(lock_file)
                            try:
                                with guard:
                                    active += 1
                                    max_active = max(max_active, active)
                                try:
                                    value = int(
                                        state_path.read_text(encoding="utf-8")
                                    )
                                    time.sleep(0.001)
                                    state_path.write_text(
                                        str(value + 1), encoding="utf-8"
                                    )
                                finally:
                                    with guard:
                                        active -= 1
                            finally:
                                unlock(lock_file)
                except BaseException as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker) for _ in range(6)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
                self.assertFalse(thread.is_alive())

            self.assertEqual(errors, [])
            self.assertEqual(max_active, 1)
            self.assertEqual(state_path.read_text(encoding="utf-8"), "60")

    def test_lock_released_when_with_block_exits_by_exception(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            with self.assertRaises(RuntimeError):
                with lock_path.open("a", encoding="utf-8") as lock_file:
                    lock_exclusive(lock_file)
                    raise RuntimeError("boom")
            attempt = _LockAttempt(lock_path)
            try:
                self.assertTrue(attempt.wait(5))
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
            finally:
                attempt.close(5)

    def test_lock_released_by_unlock_in_finally_after_exception(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            with lock_path.open("a", encoding="utf-8") as lock_file:
                lock_exclusive(lock_file)
                with self.assertRaises(ValueError):
                    try:
                        raise ValueError("boom")
                    finally:
                        unlock(lock_file)
            attempt = _LockAttempt(lock_path)
            try:
                self.assertTrue(attempt.wait(5))
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
            finally:
                attempt.close(5)

    def test_other_process_is_excluded_until_it_releases(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            ready_path = Path(directory) / "ready"
            release_path = Path(directory) / "release"
            proc = None
            attempt = None
            try:
                proc = _start_child(
                    LOCK_HOLDER_SCRIPT, lock_path, ready_path, release_path
                )
                self.assertTrue(
                    _wait_for_file(ready_path, proc),
                    f"Holder process failed to acquire lock (rc={proc.poll()}).",
                )
                attempt = _LockAttempt(lock_path)
                self.assertFalse(
                    attempt.wait(0.3),
                    "Lock was acquired while another process held it.",
                )
                release_path.write_text("release", encoding="utf-8")
                proc.wait(timeout=10)
                self.assertEqual(
                    proc.returncode,
                    0,
                    proc.stderr.read() if proc.stderr else "",
                )
                self.assertTrue(
                    attempt.wait(5),
                    "Waiting process did not acquire lock after release.",
                )
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
                attempt = None
            finally:
                _cleanup_child(proc)
                if attempt is not None:
                    attempt.close(5)

    def test_lock_released_when_holding_process_is_terminated(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "guard.lock"
            ready_path = Path(directory) / "ready"
            proc = None
            attempt = None
            try:
                proc = _start_child(HOLD_FOREVER_SCRIPT, lock_path, ready_path)
                self.assertTrue(
                    _wait_for_file(ready_path, proc),
                    f"Holder process failed to acquire lock (rc={proc.poll()}).",
                )
                attempt = _LockAttempt(lock_path)
                self.assertFalse(attempt.wait(0.3))
                proc.kill()
                proc.wait(timeout=10)
                self.assertTrue(
                    attempt.wait(5),
                    "Lock was not released after holder process terminated.",
                )
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
                attempt = None
            finally:
                _cleanup_child(proc)
                if attempt is not None:
                    attempt.close(5)

    def test_posix_branch_delegates_to_fcntl_flock(self):
        calls = []
        fake_fcntl = types.ModuleType("fcntl")
        fake_fcntl.LOCK_EX = 2
        fake_fcntl.LOCK_UN = 8
        fake_fcntl.flock = lambda fd, operation: calls.append((fd, operation))

        class FakeFile:
            def fileno(self):
                return 123

        original_os_name = os.name
        missing = object()
        original_fcntl = sys.modules.get("fcntl", missing)
        sys.modules["fcntl"] = fake_fcntl
        os.name = "posix"
        try:
            spec = importlib.util.spec_from_file_location(
                "backend._file_lock_posix_probe",
                file_lock_module.__file__,
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            os.name = original_os_name
            if original_fcntl is missing:
                sys.modules.pop("fcntl", None)
            else:
                sys.modules["fcntl"] = original_fcntl

        module.lock_exclusive(FakeFile())
        module.unlock(FakeFile())
        self.assertEqual(calls, [(123, 2), (123, 8)])


class TestOrderGuardCrossProcess(unittest.TestCase):
    def test_corrupt_state_error_releases_guard_lock(self):
        with TemporaryDirectory() as directory:
            state_path = Path(directory) / "order_state.json"
            state_path.write_text("{broken", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                reserve_signal("XAUUSD", "5m", "candle-error", state_path)

            lock_path = state_path.with_suffix(state_path.suffix + ".lock")
            attempt = _LockAttempt(lock_path)
            try:
                self.assertTrue(attempt.wait(5))
                self.assertTrue(attempt.close(5))
                self.assertIsNone(attempt.error)
            finally:
                attempt.close(5)

            state_path.write_text(
                json.dumps({"reserved_signals": []}), encoding="utf-8"
            )
            self.assertTrue(
                reserve_signal("XAUUSD", "5m", "candle-error", state_path)
            )

    def test_concurrent_reservations_across_processes_allow_one(self):
        with TemporaryDirectory() as directory:
            state_path = Path(directory) / "order_state.json"
            ready_path = Path(directory) / "ready"
            go_path = Path(directory) / "go"
            proc = None
            try:
                proc = _start_child(
                    RESERVE_SCRIPT, state_path, ready_path, go_path
                )
                self.assertTrue(
                    _wait_for_file(ready_path, proc),
                    f"Reservation process failed to start (rc={proc.poll()}).",
                )
                go_path.write_text("go", encoding="utf-8")
                parent_results = [
                    reserve_signal(
                        "XAUUSD", "5m", "cross-process-candle", state_path
                    )
                    for _ in range(15)
                ]
                output, error = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, error)
                child_results = json.loads(output.strip().splitlines()[-1])
                self.assertEqual(len(child_results), 15)
                self.assertEqual(
                    sum(parent_results) + sum(child_results), 1
                )

                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    state["reserved_signals"],
                    ["XAUUSD|5m|cross-process-candle"],
                )
                self.assertTrue(
                    reserve_signal("XAUUSD", "5m", "next-candle", state_path)
                )
            finally:
                _cleanup_child(proc)


class TestAccountExecutionLockCrossProcess(unittest.TestCase):
    def test_account_lock_excludes_other_process_until_release(self):
        account_id = f"test-account-cross-process-{os.getpid()}"
        other_account_id = f"{account_id}-other"
        with TemporaryDirectory() as directory:
            ready_path = Path(directory) / "ready"
            release_path = Path(directory) / "release"
            proc = None
            thread = None
            try:
                proc = _start_child(
                    ACCOUNT_LOCK_HOLDER_SCRIPT,
                    account_id,
                    ready_path,
                    release_path,
                )
                self.assertTrue(
                    _wait_for_file(ready_path, proc),
                    f"Account lock process failed to start (rc={proc.poll()}).",
                )

                asyncio.run(
                    asyncio.wait_for(
                        _acquire_and_release_account(other_account_id),
                        timeout=5,
                    )
                )

                acquired = threading.Event()
                errors = []

                def runner():
                    try:
                        asyncio.run(
                            asyncio.wait_for(
                                _hold_account_briefly(account_id, acquired),
                                timeout=30,
                            )
                        )
                    except BaseException as exc:
                        errors.append(exc)

                thread = threading.Thread(target=runner, daemon=True)
                thread.start()
                self.assertFalse(
                    acquired.wait(0.3),
                    "Account lock was acquired while another process held it.",
                )
                release_path.write_text("release", encoding="utf-8")
                proc.wait(timeout=10)
                self.assertEqual(
                    proc.returncode,
                    0,
                    proc.stderr.read() if proc.stderr else "",
                )
                self.assertTrue(
                    acquired.wait(5),
                    "Account lock was not acquired after other process released.",
                )
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
            finally:
                release_path.write_text("release", encoding="utf-8")
                _cleanup_child(proc)
                if thread is not None:
                    thread.join(5)


async def _acquire_and_release_account(account_id):
    lock = await acquire_account_execution_lock(account_id)
    await release_account_execution_lock(lock)


async def _hold_account_briefly(account_id, acquired):
    lock = await acquire_account_execution_lock(account_id)
    try:
        acquired.set()
    finally:
        await release_account_execution_lock(lock)


if __name__ == "__main__":
    unittest.main()
