import unittest
from unittest.mock import patch

from backend.assistant_limits import (
    AssistantLimitError,
    AssistantUsageLimiter,
)


class TestAssistantUsageLimiter(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            "os.environ",
            {
                "ASSISTANT_REQUESTS_PER_MINUTE": "2",
                "ASSISTANT_DAILY_REQUEST_LIMIT": "3",
                "ASSISTANT_DAILY_TOKEN_LIMIT": "10",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.limiter = AssistantUsageLimiter()

    def test_allows_request_within_limits(self):
        self.limiter.check_and_record(5)
        self.limiter.check_and_record(5)

    def test_blocks_request_rate_exceeded(self):
        self.limiter.check_and_record(1)
        self.limiter.check_and_record(1)

        with self.assertRaisesRegex(
            AssistantLimitError, "request limit reached"
        ):
            self.limiter.check_and_record(1)

    def test_blocks_daily_request_budget_exceeded(self):
        with patch.dict(
            "os.environ",
            {"ASSISTANT_REQUESTS_PER_MINUTE": "10"},
        ):
            self.limiter.check_and_record(1)
            self.limiter.check_and_record(1)
            self.limiter.check_and_record(1)

            with self.assertRaisesRegex(
                AssistantLimitError, "daily request budget reached"
            ):
                self.limiter.check_and_record(1)

    def test_blocks_daily_token_budget_exceeded(self):
        self.limiter.check_and_record(8)

        with self.assertRaisesRegex(
            AssistantLimitError, "daily token budget reached"
        ):
            self.limiter.check_and_record(3)

    def test_rejects_negative_token_estimate(self):
        with self.assertRaises(ValueError):
            self.limiter.check_and_record(-1)

    def test_rejects_boolean_token_estimate(self):
        with self.assertRaises(ValueError):
            self.limiter.check_and_record(True)


if __name__ == "__main__":
    unittest.main()
