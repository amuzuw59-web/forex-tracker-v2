"""Cross-platform exclusive file locking for local lock files."""

import errno
import os
import time

if os.name == "nt":
    import msvcrt

    _RETRY_ERRNOS = frozenset({errno.EACCES, errno.EDEADLK, errno.EAGAIN})
    _RETRY_INTERVAL_SECONDS = 0.01

    def lock_exclusive(file_obj):
        """Block until an exclusive lock is held on the file."""
        fd = file_obj.fileno()
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if exc.errno not in _RETRY_ERRNOS:
                    raise
                time.sleep(_RETRY_INTERVAL_SECONDS)

    def unlock(file_obj):
        """Release a lock previously acquired with lock_exclusive."""
        fd = file_obj.fileno()
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def lock_exclusive(file_obj):
        """Block until an exclusive lock is held on the file."""
        fcntl.flock(file_obj.fileno(), fcntl.LOCK_EX)

    def unlock(file_obj):
        """Release a lock previously acquired with lock_exclusive."""
        fcntl.flock(file_obj.fileno(), fcntl.LOCK_UN)
