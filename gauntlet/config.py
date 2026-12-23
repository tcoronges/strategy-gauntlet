"""Settings and file locations. Everything else imports paths and settings from here."""

import os
import tomllib
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VAR = Path(os.environ.get("GAUNTLET_VAR", REPO / "var"))

MARKET_DB = VAR / "market.db"
VAULT_DB = VAR / "vault" / "locked.db"
PAPER_DB = VAR / "paper.db"
LEDGER = VAR / "ledger.jsonl"
LIVE_DIR = VAR / "live"
STATUS_DIR = VAR / "status"
REPORTS_DIR = VAR / "reports"

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


@cache
def settings() -> dict:
    return tomllib.loads((REPO / "config" / "settings.toml").read_text())


def day_ms(day: str) -> int:
    """Midnight UTC of an ISO date, in milliseconds."""
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp() * 1000)


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")


def locked_range() -> tuple[int, int]:
    """[start, end) of the locked slice in milliseconds."""
    s = settings()["locked"]
    return day_ms(s["start"]), day_ms(s["end"])


def scrub(text: str) -> str:
    """Error messages end up on GitHub; keep the home folder, and so the user name, out of them."""
    return text.replace(str(Path.home()), "~")


def bar_ms() -> int:
    return settings()["engine"]["bar_hours"] * HOUR_MS
