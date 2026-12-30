"""Fetch Danish electricity prices (elprisapi) for a price zone + grid operator.

Retrieves today's hourly prices and, when published, tomorrow's prices.
Standard library only; no third-party runtime dependencies are required.

Usage after setting up the project with uv:
    uv run elpris --zone dk1 --operator radius
    uv run elpris --zone dk2 --operator radius --json
    uv run elpris --zone dk1 --operator radius --date 2026-12-24 --unit dkk
    uv run elpris --list-operators
    uv run elpris --list-zones

If the package is installed, the console script can also be invoked directly:
    elpris --zone dk1 --operator radius

Exit codes:
    0 success (tomorrow missing is still success)
    2 invalid arguments / configuration
    3 missing or invalid API key (HTTP 401/403)
    4 unknown zone/operator (HTTP 404)
    5 network or server error after retries
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from importlib.metadata import version
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

__version__ = version("elpris")

DEFAULT_BASE_URL = "https://data.elprisapi.dk"
API_KEY_ENV_VAR = "ELPRIS_API_KEY"
ZONES = ("dk1", "dk2")
ZONE_LABELS = {
    "dk1": "DK1 - West of the Great Belt (Jutland and Funen)",
    "dk2": "DK2 - East of the Great Belt (Zealand and Bornholm)",
}
UNITS = ("ore", "dkk")
UNIT_LABEL = {
    "ore": "\u00f8re/kWh",
    "dkk": "DKK/kWh",
    "ore_per_kwh": "\u00f8re/kWh",
    "dkk_per_kwh": "DKK/kWh",
}
COMPONENTS = (
    ("spot_price", "Spot"),
    ("electricity_tax", "Elafgift"),
    ("system_tariff", "System"),
    ("transmission_tariff", "Transmission"),
    ("grid_tariff", "Nettarif"),
    ("total_excl_vat", "Ekskl. moms"),
    ("vat", "Moms"),
    ("total", "Total"),
)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_NOT_FOUND = 4
EXIT_NETWORK = 5


class ElprisError(Exception):
    """Error carrying a process exit code and optional HTTP status."""

    def __init__(
        self, message: str, exit_code: int = EXIT_NETWORK, status: int | None = None
    ):
        super().__init__(message)
        self.exit_code = exit_code
        self.status = status


# --------------------------------------------------------------------------- #
# Time zone handling
# --------------------------------------------------------------------------- #


def _copenhagen_tz():
    """Return Europe/Copenhagen tzinfo (fixed CET offset as a last resort)."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Europe/Copenhagen")
    except Exception:
        from datetime import timezone

        return timezone(timedelta(hours=1), "CET")


def danish_now() -> datetime:
    """Current wall clock in Europe/Copenhagen, never the host's local zone."""
    return datetime.now(_copenhagen_tz())


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #


class Client:
    """Minimal elprisapi client with retries and helpful errors."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str = "",
        timeout: float = 20.0,
        retries: int = 3,
        verbose: bool = False,
    ):
        self.base_url = str(base_url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = str(api_key or "").strip()
        self.timeout = float(timeout)
        self.retries = max(0, int(retries))
        self.verbose = bool(verbose)

    def log(self, message: str) -> None:
        if self.verbose:
            print(f"[elpris] {message}", file=sys.stderr)

    def _get(
        self, path: str, params: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        query = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        if query:
            url = f"{url}?{urlencode(query)}"
        headers = {
            "Accept": "application/json",
            "User-Agent": f"elpris/{__version__}",
        }
        if self.api_key:
            headers["X-Api-Key"] = self.api_key

        last_error: ElprisError | None = None
        for attempt in range(self.retries + 1):
            request = Request(url, headers=headers, method="GET")
            try:
                self.log(f"GET {url}")
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                try:
                    data = json.loads(raw.decode("utf-8"))
                except ValueError as exc:
                    raise ElprisError(
                        f"Invalid JSON response from {url}: {exc}"
                    ) from exc
                if not isinstance(data, dict):
                    raise ElprisError(f"Unexpected response shape from {url}")
                return data
            except HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                detail = ""
                try:
                    detail = str(json.loads(body).get("error") or "")
                except Exception:
                    detail = body.strip()[:300]
                status = int(exc.code or 0)
                if status in (401, 403):
                    raise ElprisError(
                        "Missing or invalid API key. Get a free key at https://elprisapi.dk/ "
                        "then pass it with --api-key or set ELPRIS_API_KEY."
                        + (f" (server: {detail})" if detail else ""),
                        exit_code=EXIT_AUTH,
                        status=status,
                    ) from exc
                if status == 404:
                    raise ElprisError(
                        detail or "Unknown zone or operator (HTTP 404).",
                        exit_code=EXIT_NOT_FOUND,
                        status=status,
                    ) from exc
                if status == 400:
                    raise ElprisError(
                        detail or "Invalid request parameters (HTTP 400).",
                        exit_code=EXIT_USAGE,
                        status=status,
                    ) from exc
                last_error = ElprisError(
                    f"HTTP {status} from {url}" + (f": {detail}" if detail else ""),
                    exit_code=EXIT_NETWORK,
                    status=status,
                )
            except (URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = ElprisError(
                    f"Network error for {url}: {reason}", exit_code=EXIT_NETWORK
                )
            if attempt < self.retries:
                delay = 1.5 * (2**attempt)
                self.log(f"retrying in {delay:.1f}s after: {last_error}")
                time.sleep(delay)
        raise last_error or ElprisError(f"Request failed: {url}")

    # -- endpoints ---------------------------------------------------------- #

    def health(self) -> dict[str, Any]:
        """Unauthenticated health check (latest_spot_date hint)."""
        return self._get("/api/v1/health")

    def prices(
        self,
        zone: str,
        operator: str | None = None,
        day: str | None = None,
        unit: str = "ore",
    ) -> dict[str, Any]:
        """Full price breakdown per hour, optionally including grid tariff."""
        path = f"/api/v1/prices/{zone}"
        if operator:
            path = f"{path}/{operator}"
        return self._get(path, {"date": day, "unit": unit})

    def operators(self) -> dict[str, Any]:
        return self._get("/api/v1/operators")

    def operator(self, slug: str) -> dict[str, Any]:
        return self._get(f"/api/v1/operators/{slug}")

    def system_tariffs(self, day: str | None = None) -> dict[str, Any]:
        return self._get("/api/v1/tariffs/system", {"date": day})


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #


def fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def hour_label(value: Any) -> str:
    """'2026-12-26T14:00:00+01:00' -> '14:00'."""
    text = str(value or "")
    if "T" in text:
        return text.split("T", 1)[1][:5]
    return text


def summarize(prices: list[dict[str, Any]], top: int = 3) -> dict[str, Any]:
    """Min/max/avg totals plus cheapest and most expensive hours."""
    rows = [row for row in prices if isinstance(row, dict)]
    totals = [float(row["total"]) for row in rows if row.get("total") is not None]
    spot = [
        float(row["spot_price"]) for row in rows if row.get("spot_price") is not None
    ]
    summary: dict[str, Any] = {"hours": len(rows)}
    if totals:
        summary["total_min"] = round(min(totals), 4)
        summary["total_max"] = round(max(totals), 4)
        summary["total_avg"] = round(sum(totals) / len(totals), 4)
    if spot:
        summary["spot_min"] = round(min(spot), 4)
        summary["spot_max"] = round(max(spot), 4)
        summary["spot_avg"] = round(sum(spot) / len(spot), 4)
    ranked = [row for row in rows if row.get("total") is not None]
    if ranked:
        ranked.sort(key=lambda row: float(row["total"]))
        count = max(1, int(top))
        summary["cheapest_hours"] = [
            {
                "hour": hour_label(row.get("hour")),
                "total": round(float(row["total"]), 4),
            }
            for row in ranked[:count]
        ]
        summary["most_expensive_hours"] = [
            {
                "hour": hour_label(row.get("hour")),
                "total": round(float(row["total"]), 4),
            }
            for row in reversed(ranked[-count:])
        ]
    return summary


def render_table(prices: list[dict[str, Any]], wide: bool = False) -> str:
    """Render hourly rows either compactly or with every component."""
    lines: list[str] = []
    if wide:
        header = "Hour  " + "".join(f"{label:>15}" for _key, label in COMPONENTS)
        lines.append(header)
        lines.append("-" * len(header))
        for row in prices:
            cells = "".join(f"{fmt(row.get(key)):>15}" for key, _label in COMPONENTS)
            lines.append(f"{hour_label(row.get('hour')):<6}{cells}")
    else:
        header = (
            f"{'Hour':<6}{'Spot':>10}{'Tariffs':>10}"
            f"{'Excl.VAT':>11}{'VAT':>9}{'Total':>10}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for row in prices:
            parts = [
                row.get(key)
                for key in (
                    "electricity_tax",
                    "system_tariff",
                    "transmission_tariff",
                    "grid_tariff",
                )
            ]
            tariff_sum = None
            if all(part is not None for part in parts):
                tariff_sum = sum(float(part) for part in parts)
            lines.append(
                f"{hour_label(row.get('hour')):<6}"
                f"{fmt(row.get('spot_price')):>10}{fmt(tariff_sum):>10}"
                f"{fmt(row.get('total_excl_vat')):>11}"
                f"{fmt(row.get('vat')):>9}{fmt(row.get('total')):>10}"
            )
    return "\n".join(lines)


def render_day(
    payload: dict[str, Any],
    unit_override: str | None = None,
    wide: bool = False,
    top: int = 3,
) -> str:
    """Human-readable block for one day of prices."""
    prices = [row for row in payload.get("prices") or [] if isinstance(row, dict)]
    unit = UNIT_LABEL.get(
        str(payload.get("unit") or unit_override or "ore"), "\u00f8re/kWh"
    )
    operator = payload.get("operator") or {}
    if isinstance(operator, dict):
        operator_name = operator.get("name") or operator.get("slug")
    else:
        operator_name = str(operator)
    operator_name = operator_name or "none (no grid tariff)"

    bits = [
        f"Zone: {str(payload.get('zone') or '?').upper()}",
        f"Operator: {operator_name}",
    ]
    if payload.get("date"):
        bits.append(f"Date: {payload['date']}")
    if payload.get("start") or payload.get("end"):
        bits.append(f"Range: {payload.get('start')} .. {payload.get('end')}")
    bits.append(f"Unit: {unit}")

    out = [" | ".join(str(bit) for bit in bits), ""]
    if not prices:
        out.append("No prices returned for this date.")
        return "\n".join(out)

    out.append(render_table(prices, wide=wide))
    summary = summarize(prices, top=top)
    if summary.get("total_avg") is not None:
        out.append("")
        out.append(
            f"Day summary (incl. VAT): avg {fmt(summary['total_avg'])} | "
            f"min {fmt(summary['total_min'])} | max {fmt(summary['total_max'])} "
            f"{unit} over {summary['hours']} hours"
        )
        if summary.get("spot_avg") is not None:
            out.append(
                f"Spot only: avg {fmt(summary['spot_avg'])} | "
                f"min {fmt(summary['spot_min'])} | max {fmt(summary['spot_max'])} {unit}"
            )
        cheapest = summary.get("cheapest_hours") or []
        priciest = summary.get("most_expensive_hours") or []
        if cheapest:
            out.append(
                "Cheapest: "
                + ", ".join(
                    f"{item['hour']} ({fmt(item['total'])})" for item in cheapest
                )
            )
        if priciest:
            out.append(
                "Most expensive: "
                + ", ".join(
                    f"{item['hour']} ({fmt(item['total'])})" for item in priciest
                )
            )
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Core commands
# --------------------------------------------------------------------------- #


def fetch_day(
    client: Client, zone: str, operator: str | None, day: date, unit: str
) -> dict[str, Any]:
    payload = client.prices(zone, operator, day=day.isoformat(), unit=unit)
    payload.setdefault("zone", zone)
    payload.setdefault("date", day.isoformat())
    payload.setdefault("unit", "ore_per_kwh" if unit == "ore" else "dkk_per_kwh")
    if operator and not payload.get("operator"):
        payload["operator"] = {"slug": operator, "name": operator}
    return payload


def cmd_prices(
    client: Client,
    zone: str,
    operator: str | None,
    unit: str,
    day: str | None,
    days: int,
    include_tomorrow: bool,
    as_json: bool,
    wide: bool,
    top: int,
) -> int:
    if zone not in ZONES:
        raise ElprisError(
            f"Invalid zone '{zone}'. Use one of: {', '.join(ZONES)}.",
            exit_code=EXIT_USAGE,
        )

    now = danish_now()
    result: dict[str, Any] = {
        "zone": zone,
        "operator": {"slug": operator} if operator else None,
        "unit": "ore_per_kwh" if unit == "ore" else "dkk_per_kwh",
        "timezone": "Europe/Copenhagen",
        "generated_at": now.isoformat(timespec="seconds"),
        "tomorrow_available": None,
        "days": [],
        "warnings": [],
    }

    if day:
        start = datetime.strptime(day, "%Y-%m-%d").date()
        wanted = [start + timedelta(days=i) for i in range(max(1, days))]
        include_tomorrow = False
    else:
        today = now.date()
        wanted = [today + timedelta(days=i) for i in range(max(1, days))]
        if include_tomorrow and len(wanted) == 1:
            wanted.append(today + timedelta(days=1))

    latest_spot_date = None
    if include_tomorrow:
        # The health endpoint reports the newest date with spot prices, which
        # lets us tell "not published yet" apart from "something else broke".
        try:
            latest_spot_date = client.health().get("latest_spot_date")
        except ElprisError as exc:
            client.log(f"health check failed: {exc}")

    for target in wanted:
        entry: dict[str, Any] = {
            "date": target.isoformat(),
            "status": "ok",
            "prices": [],
        }
        try:
            payload = fetch_day(client, zone, operator, target, unit)
            prices = [
                row for row in payload.get("prices") or [] if isinstance(row, dict)
            ]
            entry.update(
                prices=prices,
                hours=len(prices),
                summary=summarize(prices, top=top),
                operator=payload.get("operator"),
            )
            if not prices:
                entry["status"] = "not_published"
                entry["note"] = (
                    "No hourly prices returned. Tomorrow's prices are normally "
                    "published around 13:00 Danish time; before that the day is empty."
                )
        except ElprisError as exc:
            if exc.exit_code in (EXIT_AUTH, EXIT_NOT_FOUND, EXIT_USAGE):
                raise
            entry["status"] = "error"
            entry["error"] = str(exc)
        result["days"].append(entry)

    # If nothing at all succeeded, this is a failure, not a partial result.
    if not any(day.get("status") in ("ok", "not_published") for day in result["days"]):
        details = "; ".join(
            str(day.get("error") or day.get("status")) for day in result["days"]
        )
        raise ElprisError(
            f"Could not fetch any prices: {details}", exit_code=EXIT_NETWORK
        )

    if include_tomorrow and len(result["days"]) > 1:
        tomorrow = result["days"][-1]
        available = tomorrow.get("status") == "ok" and bool(tomorrow.get("prices"))
        result["tomorrow_available"] = available
        if not available:
            hint = (
                "Tomorrow's prices are not published yet "
                "(they usually appear around 13:00 Danish time)."
            )
            if latest_spot_date:
                hint += f" API reports spot prices up to {latest_spot_date}."
            result["warnings"].append(hint)

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return EXIT_OK

    print(f"ElprisAPI | fetched {result['generated_at']} ({result['timezone']})")
    print()
    for index, entry in enumerate(result["days"]):
        if index:
            print()
        has_prices = entry.get("status") == "ok" and entry.get("prices")
        if has_prices:
            if day:
                header = entry["date"]
            elif index == 0:
                header = "TODAY"
            elif index == 1:
                header = "TOMORROW"
            else:
                header = entry["date"]
            print(f"=== {header} ({entry['date']}) ===")
            pretty = {
                "zone": result["zone"],
                "operator": entry.get("operator") or result.get("operator"),
                "date": entry["date"],
                "unit": result["unit"],
                "prices": entry["prices"],
            }
            print(render_day(pretty, unit_override=unit, wide=wide, top=top))
        else:
            print(f"=== {entry['date']} ===")
            reason = entry.get("note") or entry.get("error") or entry.get("status")
            print(f"Not available: {reason}")
    if result.get("warnings"):
        print()
        for warning in result["warnings"]:
            print(f"Note: {warning}")
    return EXIT_OK


def cmd_operators(client: Client, as_json: bool) -> int:
    data = client.operators()
    operators = data.get("operators") or []
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"{'slug':<24}{'name':<26}company")
    print("-" * 86)
    for item in operators:
        print(
            f"{item.get('slug')!s:<24}{item.get('name')!s:<26}"
            f"{item.get('company') or ''}"
        )
    print(f"\n{len(operators)} grid operators.")
    return EXIT_OK


def cmd_zones(as_json: bool) -> int:
    payload = {"zones": [{"zone": zone, "label": ZONE_LABELS[zone]} for zone in ZONES]}
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    for item in payload["zones"]:
        print(f"{item['zone']}: {item['label']}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch Danish electricity prices (today, plus tomorrow when "
            "published) for a price zone and grid operator."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  uv run elpris --zone dk1 --operator radius\n"
            "  uv run elpris --zone dk2 --operator radius --json\n"
            "  uv run elpris --zone dk1 --operator radius "
            "--date 2026-12-24 --unit dkk\n"
            "  uv run elpris --zone dk1 --no-tomorrow --wide\n"
            "  uv run elpris --list-operators\n"
            "\n"
            "After installation, use 'elpris' instead of 'uv run elpris'.\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"elpris {__version__}")
    parser.add_argument("--zone", "-z", default=None, help="price area: dk1 or dk2")
    parser.add_argument(
        "--operator",
        "-o",
        default=None,
        help="grid operator slug, e.g. radius, n1, trefor-el-net "
        "(omit for prices without grid tariff)",
    )
    parser.add_argument(
        "--api-key", "-k", default=None, help="ElprisAPI key (or set ELPRIS_API_KEY)"
    )
    parser.add_argument(
        "--date",
        "-d",
        default=None,
        help="Danish calendar day YYYY-MM-DD (default: today)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=1,
        help="days to fetch starting at --date/today (default 1, max 31)",
    )
    parser.add_argument(
        "--unit",
        "-u",
        default="ore",
        choices=list(UNITS),
        help="ore (default) or dkk per kWh",
    )
    parser.add_argument(
        "--no-tomorrow",
        action="store_true",
        help="only fetch today (do not look for tomorrow)",
    )
    parser.add_argument(
        "--json", action="store_true", help="machine-readable JSON output"
    )
    parser.add_argument(
        "--wide",
        action="store_true",
        help="print every price component (default: compact view)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=3,
        help="how many cheapest/priciest hours to highlight (default 3)",
    )
    parser.add_argument(
        "--list-operators", action="store_true", help="list all grid operators and exit"
    )
    parser.add_argument(
        "--list-zones", action="store_true", help="list price zones and exit"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("ELPRISAPI_BASE_URL", DEFAULT_BASE_URL),
        help=f"API base URL (default {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="HTTP timeout in seconds (default 20)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="retries on 429/5xx/network errors (default 3)",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="log requests to stderr"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_zones:
        return cmd_zones(args.json)

    if args.days < 1 or args.days > 31:
        parser.error("--days must be between 1 and 31")

    if args.date:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            parser.error(f"invalid --date '{args.date}', expected YYYY-MM-DD")

    if args.api_key:
        api_key = args.api_key
    else:
        api_key = os.environ.get(API_KEY_ENV_VAR, "").strip()

    client = Client(
        base_url=args.base_url,
        api_key=api_key,
        timeout=args.timeout,
        retries=args.retries,
        verbose=args.verbose,
    )

    try:
        if args.list_operators:
            return cmd_operators(client, args.json)
        if not api_key:
            raise ElprisError(
                "No API key configured. Pass --api-key or set the ELPRIS_API_KEY "
                "environment variable. A free key is available at https://elprisapi.dk/",
                exit_code=EXIT_USAGE,
            )
        if not args.zone:
            raise ElprisError("Missing --zone (dk1 or dk2).", exit_code=EXIT_USAGE)
        return cmd_prices(
            client=client,
            zone=str(args.zone).strip().lower(),
            operator=(str(args.operator).strip().lower() or None)
            if args.operator
            else None,
            unit=args.unit,
            day=args.date,
            days=args.days,
            include_tomorrow=not args.no_tomorrow,
            as_json=args.json,
            wide=args.wide,
            top=max(1, args.top),
        )
    except ElprisError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
