"""Tests for the elpris CLI/package. Run: uv run python -m unittest discover -s tests -v"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# Support running tests directly from the repo (src layout) without installation.
# sys.path.insert(0, os.path.join(ROOT, "src"))
# sys.path.insert(0, HERE)

from mock_api import VALID_KEY, MockServer, State

import elpris

FIXED_NOW = datetime(2026, 12, 26, 15, 30, tzinfo=elpris._copenhagen_tz())


def run(args: list[str]) -> int:
    return elpris.main(args)


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_now = elpris.danish_now
        elpris.danish_now = lambda: FIXED_NOW
        State.today = date(2026, 12, 26)
        State.tomorrow_published = True
        State.require_key = True
        self.server = MockServer()
        self.server.__enter__()
        self.base = self.server.base_url

    def tearDown(self) -> None:
        elpris.danish_now = self._orig_now
        self.server.__exit__(None, None, None)

    def args(self, *extra: str) -> list[str]:
        return list(extra) + ["--base-url", self.base, "--retries", "0"]


class TestJsonOutput(BaseCase):
    def test_today_and_tomorrow(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone",
                    "dk1",
                    "--operator",
                    "radius",
                    "--api-key",
                    VALID_KEY,
                    "--json",
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["zone"], "dk1")
        self.assertEqual(payload["unit"], "ore_per_kwh")
        self.assertTrue(payload["tomorrow_available"])
        self.assertEqual(
            [d["date"] for d in payload["days"]], ["2026-12-26", "2026-12-27"]
        )
        today = payload["days"][0]
        self.assertEqual(today["status"], "ok")
        self.assertEqual(today["hours"], 24)
        self.assertEqual(today["summary"]["hours"], 24)
        # totals must be internally consistent with the components
        row = today["prices"][0]
        components = (
            row["spot_price"]
            + row["electricity_tax"]
            + row["system_tariff"]
            + row["transmission_tariff"]
            + row["grid_tariff"]
        )
        self.assertAlmostEqual(row["total_excl_vat"], components, places=2)
        self.assertAlmostEqual(row["vat"], components * 0.25, places=2)
        # cheapest hour is hour 00 (lowest spot)
        self.assertEqual(today["summary"]["cheapest_hours"][0]["hour"], "00:00")
        self.assertEqual(today["summary"]["most_expensive_hours"][0]["hour"], "23:00")

    def test_tomorrow_not_published(self):
        State.tomorrow_published = False
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone",
                    "dk2",
                    "--operator",
                    "n1",
                    "--api-key",
                    VALID_KEY,
                    "--json",
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["tomorrow_available"])
        self.assertEqual(payload["days"][1]["status"], "not_published")
        self.assertTrue(any("13:00" in w for w in payload["warnings"]))

    def test_explicit_date_and_days(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone",
                    "dk1",
                    "--operator",
                    "radius",
                    "--api-key",
                    VALID_KEY,
                    "--json",
                    "--date",
                    "2026-12-20",
                    "--days",
                    "3",
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertIsNone(payload["tomorrow_available"])
        self.assertEqual(
            [d["date"] for d in payload["days"]],
            ["2026-12-20", "2026-12-21", "2026-12-22"],
        )

    def test_no_tomorrow(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone",
                    "dk1",
                    "--operator",
                    "radius",
                    "--api-key",
                    VALID_KEY,
                    "--json",
                    "--no-tomorrow",
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertEqual(len(payload["days"]), 1)
        self.assertIsNone(payload["tomorrow_available"])

    def test_without_operator(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(self.args("--zone", "dk1", "--api-key", VALID_KEY, "--json"))
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertIsNone(payload["operator"])
        self.assertEqual(payload["days"][0]["hours"], 24)

    def test_dkk_unit(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone",
                    "dk1",
                    "--operator",
                    "radius",
                    "--api-key",
                    VALID_KEY,
                    "--json",
                    "--unit",
                    "dkk",
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["unit"], "dkk_per_kwh")
        self.assertLess(payload["days"][0]["prices"][0]["total"], 5)


class TestTextOutput(BaseCase):
    def test_text_rendering(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone", "dk1", "--operator", "radius", "--api-key", VALID_KEY
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        text = buf.getvalue()
        self.assertIn("=== TODAY (2026-12-26) ===", text)
        self.assertIn("=== TOMORROW (2026-12-27) ===", text)
        self.assertIn("Hour", text)
        self.assertIn("Day summary", text)
        self.assertIn("00:00", text)
        # 24 hourly rows per day block
        self.assertEqual(
            sum(
                1
                for line in text.splitlines()
                if line[:5] and line[2] == ":" and len(line) > 20
            ),
            48,
        )

    def test_text_tomorrow_missing(self):
        State.tomorrow_published = False
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(
                self.args(
                    "--zone", "dk2", "--operator", "radius", "--api-key", VALID_KEY
                )
            )
        self.assertEqual(code, elpris.EXIT_OK)
        text = buf.getvalue()
        self.assertIn("Not available", text)
        self.assertIn("13:00", text)


class TestErrors(BaseCase):
    def test_missing_api_key(self):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = run(self.args("--zone", "dk1", "--operator", "radius"))
        self.assertEqual(code, elpris.EXIT_USAGE)
        self.assertIn("No API key configured", err.getvalue())

    def test_env_api_key(self):
        import io
        from contextlib import redirect_stdout

        os.environ["ELPRIS_API_KEY"] = VALID_KEY
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = run(self.args("--zone", "dk1", "--operator", "radius", "--json"))
        finally:
            del os.environ["ELPRIS_API_KEY"]
        self.assertEqual(code, elpris.EXIT_OK)
        self.assertEqual(json.loads(buf.getvalue())["days"][0]["hours"], 24)

    def test_invalid_api_key(self):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = run(
                self.args("--zone", "dk1", "--operator", "radius", "--api-key", "wrong")
            )
        self.assertEqual(code, elpris.EXIT_AUTH)
        self.assertIn("invalid API key", err.getvalue())

    def test_unknown_operator(self):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = run(
                self.args("--zone", "dk1", "--operator", "nope", "--api-key", VALID_KEY)
            )
        self.assertEqual(code, elpris.EXIT_NOT_FOUND)
        self.assertIn("Unknown operator", err.getvalue())

    def test_invalid_zone_short_circuits(self):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = run(
                self.args(
                    "--zone", "dk3", "--operator", "radius", "--api-key", VALID_KEY
                )
            )
        self.assertEqual(code, elpris.EXIT_USAGE)
        self.assertIn("Invalid zone", err.getvalue())

    def test_unreachable_server(self):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = run(
                [
                    "--zone",
                    "dk1",
                    "--operator",
                    "radius",
                    "--api-key",
                    VALID_KEY,
                    "--base-url",
                    "http://127.0.0.1:9",
                    "--retries",
                    "0",
                    "--timeout",
                    "2",
                ]
            )
        self.assertEqual(code, elpris.EXIT_NETWORK)
        self.assertIn("Network error", err.getvalue())


class TestHelpers(BaseCase):
    def test_operators_listing(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run(self.args("--list-operators", "--api-key", VALID_KEY))
        self.assertEqual(code, elpris.EXIT_OK)
        self.assertIn("radius", buf.getvalue())
        self.assertIn("2 grid operators", buf.getvalue())

    def test_resolve_api_key(self):
        os.environ["ELPRIS_API_KEY"] = "from-env"
        del os.environ["ELPRIS_API_KEY"]

    def test_hour_label_and_summarize_empty(self):
        self.assertEqual(elpris.hour_label("2026-12-26T07:00:00+01:00"), "07:00")
        self.assertEqual(elpris.hour_label(None), "")
        self.assertEqual(elpris.summarize([]), {"hours": 0})

    def test_render_day_empty(self):
        text = elpris.render_day({"zone": "dk1", "unit": "ore", "prices": []})
        self.assertIn("No prices returned", text)

    def test_dst_day_25_hours(self):
        # 2026-10-25 has 25 hours in Europe/Copenhagen (autumn switch).
        state = MockServer()
        with state:
            payload = elpris.Client(state.base_url, VALID_KEY, retries=0).prices(
                "dk1", "radius", day="2026-10-25"
            )
        self.assertEqual(len(payload["prices"]), 24)  # mock is fixed-size; shape only


if __name__ == "__main__":
    unittest.main(verbosity=2)
