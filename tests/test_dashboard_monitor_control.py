import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from backend.api import app


class TestDashboardMonitorControl(unittest.TestCase):
    def setUp(self):
        self.original_config = {
            key: app.config.get(key)
            for key in (
                "SECRET_KEY",
                "DASHBOARD_PASSWORD_HASH",
                "SESSION_COOKIE_SECURE",
                "TESTING",
            )
        }

        app.config.update(
            TESTING=True,
            SECRET_KEY="dashboard-control-test-secret",
            DASHBOARD_PASSWORD_HASH=generate_password_hash(
                "test-dashboard-password"
            ),
            SESSION_COOKIE_SECURE=False,
        )

        self.client = app.test_client()
        self.login()

    def tearDown(self):
        for key, value in self.original_config.items():
            app.config[key] = value

    def csrf_token(self):
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def login(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            token = session["csrf_token"]

        response = self.client.post(
            "/login",
            data={
                "csrf_token": token,
                "password": "test-dashboard-password",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_unauthenticated_request_redirects_to_login(self):
        client = app.test_client()
        response = client.post(
            "/dashboard/monitor-control",
            data={"desired_state": "paused"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_invalid_csrf_is_rejected(self):
        response = self.client.post(
            "/dashboard/monitor-control",
            data={
                "csrf_token": "invalid-token",
                "desired_state": "paused",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_desired_state_is_rejected(self):
        response = self.client.post(
            "/dashboard/monitor-control",
            data={
                "csrf_token": self.csrf_token(),
                "desired_state": "anything-else",
            },
        )
        self.assertEqual(response.status_code, 400)

    @patch("backend.monitor_control.set_desired_monitor_state")
    def test_valid_pause_request(self, set_state):
        response = self.client.post(
            "/dashboard/monitor-control",
            data={
                "csrf_token": self.csrf_token(),
                "desired_state": "paused",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/dashboard", response.headers["Location"])
        set_state.assert_called_once_with("paused")

    @patch("backend.monitor_control.set_desired_monitor_state")
    def test_valid_resume_request(self, set_state):
        response = self.client.post(
            "/dashboard/monitor-control",
            data={
                "csrf_token": self.csrf_token(),
                "desired_state": "running",
            },
        )
        self.assertEqual(response.status_code, 302)
        set_state.assert_called_once_with("running")

    @patch(
        "backend.monitor_control.set_desired_monitor_state",
        side_effect=RuntimeError("database unavailable"),
    )
    def test_database_failure_returns_503(self, set_state):
        response = self.client.post(
            "/dashboard/monitor-control",
            data={
                "csrf_token": self.csrf_token(),
                "desired_state": "paused",
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"temporarily unavailable", response.data)

    @patch(
        "backend.monitor_control.get_monitor_control_state",
        side_effect=RuntimeError("database unavailable"),
    )
    @patch("backend.dashboard_data.load_dashboard_history", return_value=[])
    @patch("backend.api._build_signal_payload", return_value=None)
    def test_dashboard_handles_control_database_failure(
        self, build_signal, load_history, get_state
    ):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Monitor controls are unavailable", response.data)

    @patch(
        "backend.monitor_control.get_monitor_control_state",
        return_value={
            "desired_state": "running",
            "actual_state": "running",
            "heartbeat_at": datetime.now(timezone.utc),
            "last_error": None,
        },
    )
    @patch("backend.dashboard_data.load_dashboard_history", return_value=[])
    @patch("backend.api._build_signal_payload", return_value=None)
    def test_dashboard_displays_responsive_worker(
        self, build_signal, load_history, get_state
    ):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Worker responsiveness", response.data)
        self.assertIn(b"Responsive", response.data)
        self.assertIn(b"Pause read-only monitor", response.data)


    @patch(
        "backend.monitor_control.get_monitor_control_state",
        return_value={
            "desired_state": "running",
            "actual_state": "stopped",
            "heartbeat_at": datetime.now(timezone.utc),
            "last_error": None,
        },
    )
    @patch("backend.dashboard_data.load_dashboard_history", return_value=[])
    @patch("backend.api._build_signal_payload", return_value=None)
    def test_stopped_worker_is_not_reported_responsive(
        self, build_signal, load_history, get_state
    ):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Unresponsive or unknown", response.data)


if __name__ == "__main__":
    unittest.main()
