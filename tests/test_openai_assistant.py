import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from backend.openai_assistant import ask_assistant


class MockResponse:
    def __init__(self, payload):
        self.data = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.data


class RawMockResponse(MockResponse):
    def __init__(self, data):
        self.data = data


class TestOpenAIAssistant(unittest.TestCase):

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_api_key(self):
        with self.assertRaisesRegex(RuntimeError, "API key is not configured"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-only-key",
        "OPENAI_MODEL": "gpt-5.5",
    })
    def test_successful_response(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse({
            "output": [{
                "type": "message",
                "content": [{
                    "type": "output_text",
                    "text": "EURUSD signal explanation.",
                }],
            }],
        })

        answer = ask_assistant("Explain EURUSD")

        self.assertEqual(answer, "EURUSD signal explanation.")

        request = mock_urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))

        self.assertEqual(payload["model"], "gpt-5.5")
        self.assertEqual(
            request.full_url,
            "https://api.openai.com/v1/responses",
        )
        self.assertFalse(payload["store"])
        self.assertEqual(payload["max_output_tokens"], 350)
        self.assertEqual(mock_urlopen.call_args.kwargs["timeout"], 30)

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_authentication_error(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            "https://api.openai.com/v1/responses",
            401,
            "Unauthorized",
            {},
            io.BytesIO(),
        )

        with self.assertRaisesRegex(RuntimeError, "authentication or access failed"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_rate_limit_error(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            "https://api.openai.com/v1/responses",
            429,
            "Rate limited",
            {},
            io.BytesIO(),
        )

        with self.assertRaisesRegex(RuntimeError, "rate limit or quota"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_other_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            "https://api.openai.com/v1/responses",
            500,
            "Server error",
            {},
            io.BytesIO(),
        )

        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_network_error(self, mock_urlopen):
        mock_urlopen.side_effect = URLError("Network unavailable")

        with self.assertRaisesRegex(RuntimeError, "Could not reach"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_timeout(self, mock_urlopen):
        mock_urlopen.side_effect = TimeoutError()

        with self.assertRaisesRegex(RuntimeError, "Could not reach"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_empty_assistant_response(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse({"output": []})

        with self.assertRaisesRegex(RuntimeError, "no assistant text"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_malformed_json_response(self, mock_urlopen):
        mock_urlopen.return_value = RawMockResponse(b"not-json")

        with self.assertRaisesRegex(RuntimeError, "invalid response"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_non_object_response(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse(["unexpected"])

        with self.assertRaisesRegex(RuntimeError, "invalid response"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_incomplete_response_is_rejected(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse({
            "status": "incomplete",
            "output": [],
        })

        with self.assertRaisesRegex(RuntimeError, "not completed"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_non_string_assistant_text_is_rejected(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse({
            "output": [{
                "type": "message",
                "content": [{
                    "type": "output_text",
                    "text": 123,
                }],
            }],
        })

        with self.assertRaisesRegex(RuntimeError, "invalid assistant text"):
            ask_assistant("Explain EURUSD")

    @patch("backend.openai_assistant.urlopen")
    @patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-key"})
    def test_oversized_assistant_text_is_rejected(self, mock_urlopen):
        mock_urlopen.return_value = MockResponse({
            "output": [{
                "type": "message",
                "content": [{
                    "type": "output_text",
                    "text": "x" * 5001,
                }],
            }],
        })

        with self.assertRaisesRegex(RuntimeError, "size limit"):
            ask_assistant("Explain EURUSD")


if __name__ == "__main__":
    unittest.main()
