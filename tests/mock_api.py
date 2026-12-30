"""Tiny in-process ElprisAPI-shaped mock used by the test suite."""

from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import parse_qs, urlparse

VALID_KEY = "test-key"


def _hours(day: str) -> list[dict[str, Any]]:
    rows = []
    for hour in range(24):
        spot = 20.0 + hour
        tax, system, transmission, grid = 0.80, 5.40, 4.80, 23.10
        excl = spot + tax + system + transmission + grid
        vat = excl * 0.25
        rows.append(
            {
                "hour": f"{day}T{hour:02d}:00:00+01:00",
                "spot_price": round(spot, 2),
                "electricity_tax": tax,
                "system_tariff": system,
                "transmission_tariff": transmission,
                "grid_tariff": grid,
                "total_excl_vat": round(excl, 2),
                "vat": round(vat, 2),
                "total": round(excl + vat, 2),
            }
        )
    return rows


class State:
    today: date = date(2026, 12, 26)
    tomorrow_published: bool = True
    require_key: bool = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence test noise
        pass

    def _send(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path

        if path == "/api/v1/health":
            latest = State.today + timedelta(days=1 if State.tomorrow_published else 0)
            return self._send(
                200,
                {
                    "status": "ok",
                    "database": "connected",
                    "latest_spot_date": latest.isoformat(),
                },
            )

        if State.require_key and self.headers.get("X-Api-Key") != VALID_KEY:
            return self._send(
                401, {"error": "Missing API key. Provide X-Api-Key header."}
            )

        if path == "/api/v1/operators":
            return self._send(
                200,
                {
                    "operators": [
                        {
                            "slug": "radius",
                            "name": "Radius",
                            "company": "Radius Elnet A/S",
                        },
                        {"slug": "n1", "name": "N1", "company": "N1 A/S - 131"},
                    ]
                },
            )

        parts = [p for p in path.split("/") if p]
        if (
            len(parts) >= 4
            and parts[0] == "api"
            and parts[1] == "v1"
            and parts[2] == "prices"
        ):
            zone = parts[3]
            operator = parts[4] if len(parts) > 4 else None
            if zone not in ("dk1", "dk2"):
                return self._send(400, {"error": "Invalid zone. Use dk1 or dk2."})
            if operator and operator not in ("radius", "n1"):
                return self._send(404, {"error": f"Unknown operator: {operator}"})
            day = query.get("date", [State.today.isoformat()])[0]
            if (
                day
                > (
                    State.today + timedelta(days=1 if State.tomorrow_published else 0)
                ).isoformat()
            ):
                rows: list[dict[str, Any]] = []
            else:
                rows = _hours(day)
            unit = query.get("unit", ["ore"])[0]
            if unit == "dkk":
                rows = [
                    {
                        **row,
                        **{k: round(v / 100, 6) for k, v in row.items() if k != "hour"},
                    }
                    for row in rows
                ]
            payload: dict[str, Any] = {
                "zone": zone,
                "unit": "ore_per_kwh" if unit == "ore" else "dkk_per_kwh",
                "date": day,
                "prices": rows,
            }
            if operator:
                payload["operator"] = {"slug": operator, "name": operator.capitalize()}
            return self._send(200, payload)

        return self._send(404, {"error": "Not found."})


class MockServer:
    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
