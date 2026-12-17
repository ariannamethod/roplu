"""Policy tests with synthetic headers and no network access."""

import unittest

from roplu.api.gates import allowed_host, allowed_origin, headers


class LocalRequestTests(unittest.TestCase):
    def test_bound_loopback_addresses(self) -> None:
        for port in (1, 8765, 65535):
            for name in ("127.0.0.1", "localhost", "LOCALHOST"):
                host = f"{name}:{port}"
                with self.subTest(host=host):
                    self.assertTrue(allowed_host(host, port))
                    self.assertTrue(allowed_origin(f"http://{host}", port))
                    self.assertTrue(allowed_origin(None, port))

    def test_host_and_origin_require_exact_authority(self) -> None:
        for host in (
            "",
            "localhost",
            "localhost:8766",
            "127.0.0.1:08765",
            "localhost:8765 ",
            "localhost.example:8765",
            "localhost:8765/",
            "localhost:8765,localhost:8765",
            "user@localhost:8765",
            "0.0.0.0:8765",
            "[::1]:8765",
        ):
            with self.subTest(host=host):
                self.assertFalse(allowed_host(host, 8765))
                self.assertFalse(allowed_origin(f"http://{host}", 8765))

    def test_only_http_origins(self) -> None:
        for origin in (
            "",
            "null",
            "localhost:8765",
            "https://localhost:8765",
            "http://127.0.0.1:8765?x",
            "http://localhost:8765 http://localhost:8765",
        ):
            with self.subTest(origin=origin):
                self.assertFalse(allowed_origin(origin, 8765))

    def test_port_must_be_assigned(self) -> None:
        for port in (-1, 0, 65536):
            with self.subTest(port=port):
                self.assertFalse(allowed_host(f"localhost:{port}", port))
                self.assertFalse(allowed_origin(f"http://localhost:{port}", port))
                self.assertFalse(allowed_origin(None, port))


class ResponseTests(unittest.TestCase):
    def test_isolation(self) -> None:
        policy = headers()
        self.assertEqual(policy["Cache-Control"], "no-store")
        self.assertEqual(policy["Referrer-Policy"], "no-referrer")
        self.assertEqual(policy["X-Content-Type-Options"], "nosniff")
        self.assertEqual(policy["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(policy["Cross-Origin-Opener-Policy"], "same-origin")
        self.assertEqual(policy["X-Frame-Options"], "DENY")
        self.assertFalse(any(k.lower().startswith("access-control-") for k in policy))
        policy.clear()
        self.assertTrue(headers())

    def test_dashboard_sources(self) -> None:
        directives = headers()["Content-Security-Policy"].split(";")
        self.assertCountEqual(
            [part.strip() for part in directives],
            [
                "default-src 'none'",
                "script-src 'self'",
                "style-src 'self'",
                "img-src 'self'",
                "connect-src 'self'",
                "base-uri 'none'",
                "form-action 'none'",
                "frame-ancestors 'none'",
            ],
        )
