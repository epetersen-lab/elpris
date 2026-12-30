# elpris

Command line tool for fetching Danish electricity prices from [ElprisAPI](https://elprisapi.dk/) for a price zone and grid operator. The CLI retrieves today's hourly prices and, when published, tomorrow's prices.

The package has no third-party runtime dependencies.

## Install

```bash
pipx install elpris
```

Set your API key with an environment variable:

```bash
export ELPRIS_API_KEY="your-api-key"
```

A free API key is available at <https://elprisapi.dk/>. You can also pass it with `--api-key`.

## Usage

Run commands through uv:

```bash
elpris --zone dk1 --operator radius
elpris --zone dk2 --operator radius --json
elpris --zone dk1 --operator radius --date 2026-12-24 --unit dkk
elpris --zone dk1 --no-tomorrow --wide
elpris --list-operators
elpris --list-zones
```

### Useful options

| Option | Description |
| --- | --- |
| `--zone`, `-z` | Price area: `dk1` or `dk2` |
| `--operator`, `-o` | Grid operator slug, e.g. `radius` or `n1` (omit for prices without a grid tariff) |
| `--api-key`, `-k` | ElprisAPI key (or set `ELPRIS_API_KEY`) |
| `--date`, `-d` | Danish calendar day (`YYYY-MM-DD`, default: today) |
| `--days` | Number of days to fetch, starting at `--date`/today (default: 1, max: 31) |
| `--unit`, `-u` | `ore` (default) or `dkk` per kWh |
| `--no-tomorrow` | Only fetch today |
| `--json` | Machine-readable JSON output |
| `--wide` | Print every price component |
| `--list-operators` | List all grid operators and exit |
| `--list-zones` | List price zones and exit |
| --version |  Print version number |

Run `elpris --help` for the full option list.

Exit codes: `0` success, `2` invalid arguments/configuration, `3` missing or invalid API key, `4` unknown zone/operator, `5` network or server error after retries.

## Development

Uses the uv package manager.

Run the test suite with uv:

```bash
uv run python -m unittest discover -s tests -v
```

Build with uv:

```bash
uv build
```



