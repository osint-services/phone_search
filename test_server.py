import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import server


class LookupTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.env = {
            "PHONE_SEARCH_API_TOKEN": "test-token",
            "PHONE_SEARCH_QUOTA_DB": str(Path(folder) / "quota.db"),
            "PHONE_SEARCH_REQUESTS_PER_MINUTE": "10",
            "PHONE_SEARCH_LOOKUP_COST_MICRO_USD": "5",
            "PHONE_SEARCH_DAILY_BUDGET_MICRO_USD": "10",
        }
        self.enterContext(patch.dict(os.environ, self.env))
        self.provider = self.enterContext(patch.object(server, "client", Mock()))
        self.fetch = self.provider.lookups.v2.phone_numbers.return_value.fetch
        self.fetch.return_value = SimpleNamespace(valid=True, caller_name={"caller_name": "Example"})
        self.api = self.enterContext(TestClient(server.app))

    def lookup(self, header="Bearer test-token"):
        return self.api.get("/lookup/caller-name", params={"phone_number": "+12025550100"},
                            headers={"Authorization": header} if header else {})

    def test_authorization_and_health(self):
        for header in (None, "Basic test-token", "Bearer wrong"):
            response = self.lookup(header)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.api.get("/healthz").json(), {"status": "ok"})
        self.assertFalse(Path(self.env["PHONE_SEARCH_QUOTA_DB"]).exists())
        self.assertEqual(self.provider.mock_calls, [])
        self.assertEqual(self.lookup("bearer test-token").json()["caller_name"], "Example")
        self.fetch.assert_called_once_with(fields="caller_name")

    def test_fail_closed(self):
        for key, invalid in (("PHONE_SEARCH_API_TOKEN", ""),
                             ("PHONE_SEARCH_REQUESTS_PER_MINUTE", "0"),
                             ("PHONE_SEARCH_LOOKUP_COST_MICRO_USD", ""),
                             ("PHONE_SEARCH_DAILY_BUDGET_MICRO_USD", "-1"),
                             ("PHONE_SEARCH_QUOTA_DB", self.env["PHONE_SEARCH_QUOTA_DB"] + "/missing/db")):
            with self.subTest(key=key), patch.dict(os.environ, {key: invalid}):
                self.assertEqual(self.lookup().status_code, 503)
        self.assertEqual(self.provider.mock_calls, [])

    def test_concurrent_budget(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(lambda _: self.lookup().status_code, range(8)))
        self.assertEqual(sorted(statuses), [200] * 2 + [429] * 6)
        self.assertEqual(self.fetch.call_count, 2)

    def test_rate_window_across_midnight(self):
        with patch.dict(os.environ, {"PHONE_SEARCH_REQUESTS_PER_MINUTE": "1"}):
            for timestamp, expected in ((86390, 200), (86401, 429), (86450, 200)):
                with patch.object(server, "time", SimpleNamespace(time=lambda: timestamp)):
                    self.assertEqual(self.lookup().status_code, expected)
        self.assertEqual(self.fetch.call_count, 2)

    def test_provider_failure_charged_and_daily_reset(self):
        self.fetch.side_effect = RuntimeError("mock failure")
        with patch.dict(os.environ, {"PHONE_SEARCH_DAILY_BUDGET_MICRO_USD": "5"}):
            for timestamp, expected in ((100, 500), (86399, 429), (86400, 500)):
                with patch.object(server, "time", SimpleNamespace(time=lambda: timestamp)):
                    self.assertEqual(self.lookup().status_code, expected)
        self.assertEqual(self.fetch.call_count, 2)
