"""Límites del runner de demo: solo emulador y credenciales ficticias."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import demo_local


class TestLocalDemo(unittest.TestCase):
    def test_only_accepts_ministack_endpoints(self):
        for url in ("http://localhost:4566", "http://127.0.0.1:4566/",
                    "http://abc.execute-api.localhost:4566"):
            with self.subTest(url=url):
                self.assertEqual(demo_local.local_api_endpoint(url), url.rstrip("/"))
        for url in ("https://abc.execute-api.us-east-1.amazonaws.com",
                    "http://localhost.evil.example:4566", "http://localhost:8080",
                    "http://user:password@localhost:4566", "http://localhost:4566?redirect=1",
                    "http://localhost:4566#fragment", "https://localhost:4566"):
            with self.subTest(url=url), self.assertRaises(AssertionError):
                demo_local.local_api_endpoint(url)

    def test_local_environment_replaces_existing_credentials(self):
        with patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "prior-key",
                                    "AWS_SECRET_ACCESS_KEY": "prior-secret",
                                    "AWS_SESSION_TOKEN": "prior-token",
                                    "AWS_SECURITY_TOKEN": "prior-token",
                                    "AWS_PROFILE": "prior-profile",
                                    "AWS_DEFAULT_PROFILE": "prior-profile"}, clear=True):
            demo_local.local_environment()
            self.assertEqual(os.environ["AWS_ACCESS_KEY_ID"], "test")
            self.assertEqual(os.environ["AWS_SECRET_ACCESS_KEY"], "test")
            self.assertEqual(os.environ["AWS_ENDPOINT_URL"], "http://127.0.0.1:4566")
            for name in ("AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
                self.assertNotIn(name, os.environ)

    def test_custom_evidence_path_is_used_for_persistence(self):
        args = demo_local.parse_args(["--persistencia", "--output", "demo/results.json"])
        self.assertTrue(args.persistencia)
        self.assertEqual(args.output, Path("demo/results.json"))
        self.assertEqual(demo_local.parse_args([]).output,
                         demo_local.REPO / "evidencias/demo_local.json")

    def test_check_mode_does_not_write_data(self):
        self.assertTrue(demo_local.parse_args(["--check"]).check)
        with self.assertRaises(SystemExit):
            demo_local.parse_args(["--check", "--persistencia"])

    def test_find_empty_window_skips_occupied_days(self):
        from datetime import date, timedelta

        start = date(2026, 12, 20)
        occupied = {start, start + timedelta(days=1), start + timedelta(days=4)}
        window = demo_local.find_empty_window(start, lambda day: day in occupied)
        self.assertEqual(window, start + timedelta(days=6))

    def test_find_empty_window_fails_when_no_window_is_empty(self):
        from datetime import date

        with self.assertRaises(RuntimeError):
            demo_local.find_empty_window(date(2026, 12, 20), lambda day: True, max_days=6)


if __name__ == "__main__":
    unittest.main()
