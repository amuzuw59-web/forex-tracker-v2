import unittest

from werkzeug.security import generate_password_hash

from backend.api import app
from backend.dashboard_auth import _attempts, _attempts_lock


class TestDashboardAuthentication(unittest.TestCase):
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
            SECRET_KEY="dashboard-test-secret",
            DASHBOARD_PASSWORD_HASH=generate_password_hash(
                "test-dashboard-password"
            ),
            SESSION_COOKIE_SECURE=False,
        )

        self.client = app.test_client()

        with _attempts_lock:
            _attempts.clear()

    def tearDown(self):
        for key, value in self.original_config.items():
            app.config[key] = value

        with _attempts_lock:
            _attempts.clear()

    def csrf_token(self):
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def test_dashboard_redirects_when_not_authenticated(self):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_login_page_loads_and_sets_security_headers(self):
        response = self.client.get("/login")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Dashboard password", response.data)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(
            response.headers["X-Content-Type-Options"], "nosniff"
        )

    def test_login_rejects_invalid_csrf(self):
        response = self.client.post(
            "/login",
            data={
                "csrf_token": "incorrect-token",
                "password": "test-dashboard-password",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_login_rejects_wrong_password(self):
        self.client.get("/login")

        response = self.client.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(),
                "password": "incorrect-password",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Invalid login credentials", response.data)

        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 302)

    def test_valid_login_opens_dashboard(self):
        self.client.get("/login")

        response = self.client.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(),
                "password": "test-dashboard-password",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("/dashboard", response.headers["Location"])

        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Trading safety", dashboard.data)
        self.assertIn(b"does not enable automatic trading", dashboard.data)

    def test_logout_requires_csrf(self):
        self.client.get("/login")
        self.client.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(),
                "password": "test-dashboard-password",
            },
        )

        response = self.client.post("/logout")
        self.assertEqual(response.status_code, 400)

    def test_logout_clears_authenticated_session(self):
        self.client.get("/login")
        self.client.post(
            "/login",
            data={
                "csrf_token": self.csrf_token(),
                "password": "test-dashboard-password",
            },
        )

        response = self.client.post(
            "/logout",
            data={"csrf_token": self.csrf_token()},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assertEqual(
            self.client.get("/dashboard").status_code, 302
        )

    def test_login_returns_503_when_password_hash_is_missing(self):
        app.config["DASHBOARD_PASSWORD_HASH"] = ""

        response = self.client.get("/login")
        self.assertEqual(response.status_code, 503)

    def test_sixth_failed_login_is_rate_limited(self):
        self.client.get("/login")
        token = self.csrf_token()

        for _ in range(5):
            response = self.client.post(
                "/login",
                data={
                    "csrf_token": token,
                    "password": "wrong-password",
                },
            )
            self.assertEqual(response.status_code, 200)

        response = self.client.post(
            "/login",
            data={
                "csrf_token": token,
                "password": "wrong-password",
            },
        )
        self.assertEqual(response.status_code, 429)


if __name__ == "__main__":
    unittest.main()
