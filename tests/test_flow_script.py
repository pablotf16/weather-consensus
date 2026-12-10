"""Unit tests for strict assertions in scripts/test_flow.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]


def _load_test_flow():
    spec = importlib.util.spec_from_file_location(
        "test_flow", str(ROOT_DIR / "scripts" / "test_flow.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


test_flow = _load_test_flow()


class TestFlowAssertions(unittest.TestCase):
    def test_fail_two_sources_rejects_403_and_accepts_503(self) -> None:
        argv = [
            "--env",
            "local",
            "--case",
            "A",
            "--fail-sources",
            "source_1,source_2",
            "--api-endpoint",
            "http://fake",
            "--skip-verify",
        ]
        with patch.object(
            test_flow,
            "signed_request",
            return_value=(403, {"error": "UNAUTHORIZED_TENANT"}, 12.0),
        ):
            self.assertEqual(test_flow.main(argv), 1)

        with patch.object(
            test_flow,
            "signed_request",
            return_value=(
                503,
                {
                    "request_id": "req-1",
                    "error": "INSUFFICIENT_SOURCES",
                    "cause": "Only 1 of 3 sources responded",
                },
                12.0,
            ),
        ):
            self.assertEqual(test_flow.main(argv), 0)

    def test_fail_one_source_requires_200_with_partial_coverage(self) -> None:
        argv = [
            "--env",
            "local",
            "--case",
            "A",
            "--fail-sources",
            "source_1",
            "--api-endpoint",
            "http://fake",
            "--skip-verify",
        ]
        with patch.object(
            test_flow,
            "signed_request",
            return_value=(503, {"error": "INSUFFICIENT_SOURCES"}, 10.0),
        ):
            self.assertEqual(test_flow.main(argv), 1)

        with patch.object(
            test_flow,
            "signed_request",
            return_value=(
                200,
                {
                    "request_id": "req-2",
                    "summary": {
                        "sources_valid": 2,
                        "partial_coverage": True,
                    },
                },
                10.0,
            ),
        ):
            self.assertEqual(test_flow.main(argv), 0)


if __name__ == "__main__":
    unittest.main()
