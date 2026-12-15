"""In-memory request and estimated-token limits for the AI assistant."""

import os
import threading
import time
from datetime import datetime, timezone


class AssistantLimitError(RuntimeError):
    """Raised when an assistant usage limit is reached."""


class AssistantUsageLimiter:
    """Thread-safe, process-local assistant usage limiter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._requests = []
        self._daily_date = None
        self._daily_requests = 0
        self._daily_tokens = 0

    @staticmethod
    def _positive_int(name, default):
        try:
            value = int(os.environ.get(name, str(default)))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    def check_and_record(self, estimated_tokens=0):
        """Check limits and record one permitted assistant request."""
        if not isinstance(estimated_tokens, int) or isinstance(
            estimated_tokens, bool
        ) or estimated_tokens < 0:
            raise ValueError("estimated_tokens must be a non-negative integer.")

        requests_per_minute = self._positive_int(
            "ASSISTANT_REQUESTS_PER_MINUTE", 5
        )
        daily_request_limit = self._positive_int(
            "ASSISTANT_DAILY_REQUEST_LIMIT", 100
        )
        daily_token_limit = self._positive_int(
            "ASSISTANT_DAILY_TOKEN_LIMIT", 25000
        )

        now = time.monotonic()
        today = datetime.now(timezone.utc).date()

        with self._lock:
            if self._daily_date != today:
                self._daily_date = today
                self._daily_requests = 0
                self._daily_tokens = 0
                self._requests = []

            self._requests = [
                timestamp
                for timestamp in self._requests
                if now - timestamp < 60
            ]

            if len(self._requests) >= requests_per_minute:
                raise AssistantLimitError(
                    "Assistant request limit reached. Try again shortly."
                )

            if self._daily_requests >= daily_request_limit:
                raise AssistantLimitError(
                    "Assistant daily request budget reached."
                )

            if self._daily_tokens + estimated_tokens > daily_token_limit:
                raise AssistantLimitError(
                    "Assistant daily token budget reached."
                )

            self._requests.append(now)
            self._daily_requests += 1
            self._daily_tokens += estimated_tokens


assistant_usage_limiter = AssistantUsageLimiter()
