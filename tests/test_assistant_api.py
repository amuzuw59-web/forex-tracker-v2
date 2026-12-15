import unittest
from unittest.mock import patch

from backend.assistant_limits import AssistantLimitError

from backend.api import app


class TestAssistantAPI(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.limiter_patch = patch(
            "backend.api.assistant_usage_limiter.check_and_record"
        )
        self.mock_limiter = self.limiter_patch.start()
        self.addCleanup(self.limiter_patch.stop)
        self.env = patch.dict(
            "os.environ",
            {"ASSISTANT_ACCESS_TOKEN": "test-assistant-token"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def headers(self):
        return {"X-Assistant-Token": "test-assistant-token"}

    def test_missing_access_configuration(self):
        with patch.dict("os.environ", {}, clear=True):
            response = self.client.post(
                "/api/assistant",
                json={"message": "Explain EURUSD"},
            )

        self.assertEqual(response.status_code, 503)

    def test_missing_authentication_token(self):
        response = self.client.post(
            "/api/assistant",
            json={"message": "Explain EURUSD"},
        )

        self.assertEqual(response.status_code, 401)

    def test_invalid_authentication_token(self):
        response = self.client.post(
            "/api/assistant",
            headers={"X-Assistant-Token": "wrong-token"},
            json={"message": "Explain EURUSD"},
        )

        self.assertEqual(response.status_code, 401)

    def test_invalid_json_body(self):
        response = self.client.post(
            "/api/assistant",
            headers={
                **self.headers(),
                "Content-Type": "application/json",
            },
            data="{invalid json",
        )

        self.assertEqual(response.status_code, 400)

    def test_missing_message(self):
        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={},
        )

        self.assertEqual(response.status_code, 400)

    def test_empty_message(self):
        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": "   "},
        )

        self.assertEqual(response.status_code, 400)

    def test_non_string_message(self):
        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": 123},
        )

        self.assertEqual(response.status_code, 400)

    def test_oversized_message(self):
        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": "x" * 2001},
        )

        self.assertEqual(response.status_code, 413)

    @patch("backend.api.ask_assistant")
    def test_successful_authenticated_request(self, mock_assistant):
        mock_assistant.return_value = "EURUSD is currently in HOLD."

        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": "  Explain EURUSD  "},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")
        self.assertEqual(
            response.get_json()["answer"],
            "EURUSD is currently in HOLD.",
        )
        mock_assistant.assert_called_once_with("Explain EURUSD")
        self.mock_limiter.assert_called_once_with(
            len("Explain EURUSD".encode("utf-8")) + 350
        )


    def test_assistant_limit_returns_429_without_calling_openai(self):
        self.mock_limiter.side_effect = AssistantLimitError(
            "Assistant request limit reached. Try again shortly."
        )

        with patch("backend.api.ask_assistant") as mock_assistant:
            response = self.client.post(
                "/api/assistant",
                headers=self.headers(),
                json={"message": "Explain EURUSD"},
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["status"], "error")
        mock_assistant.assert_not_called()

    @patch("backend.api.ask_assistant")
    def test_assistant_runtime_error(self, mock_assistant):
        mock_assistant.side_effect = RuntimeError("OpenAI unavailable.")

        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": "Explain EURUSD"},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["status"], "error")

    @patch("backend.api.ask_assistant")
    def test_unexpected_assistant_error(self, mock_assistant):
        mock_assistant.side_effect = ValueError("Internal test error")

        response = self.client.post(
            "/api/assistant",
            headers=self.headers(),
            json={"message": "Explain EURUSD"},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json()["error"],
            "Assistant temporarily unavailable.",
        )


if __name__ == "__main__":
    unittest.main()
