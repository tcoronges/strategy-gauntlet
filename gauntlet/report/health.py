"""Is everything running on fresh data? Read by the dashboard, the backup and the watchdog.

    python -m gauntlet.report.health     # prints every check; exit code 1 if any fails
"""

import shutil
import sqlite3
import time
from dataclasses import asdict, dataclass

from gauntlet import config
from gauntlet.config import DAY_MS, HOUR_MS, scrub, settings
from gauntlet.data import coverage
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE
from gauntlet.report import status
from gauntlet.repository import code_on_disk, git
from gauntlet.research import judge, ledger


@dataclass
class Health:
    name: str
    ok: bool
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


CLOCK_ERROR = 60           # seconds; a time further in the future than this means a wrong clock
SERVICES = ("contexts", "paper", "dashboard")
INSTALLED = ("gauntlet", "config", "strategies", "deploy", "pyproject.toml")  # what the machine runs from


def recent(age: float, limit: float) -> bool:
    """Ages in seconds. A negative age is a broken clock, not a fresh result."""
    return -CLOCK_ERROR <= age <= limit


def ago(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} s ago"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.0f} h ago"


def heartbeat(label: str, name: str, limit: float) -> Health:
    beat = status.read(name)
    if beat is None:
        return Health(label, False, "has never run")
    age = time.time() - beat["t"]
    ok = beat["ok"] and recent(age, limit)
    return Health(label, ok, f"{'last ran' if beat['ok'] else 'failed'} {ago(age)}. {beat['note']}".strip())


def weekly_search(limit: float) -> Health:
    """Before its first turn the job is not overdue, unless the machine itself is older than the limit."""
    entries = ledger.read()
    if status.read("weekly") is None and entries:
        age = time.time() - entries[0]["t"] / 1000
        return Health("Weekly idea search", recent(age, limit), "has not had its first turn yet")
    return heartbeat("Weekly idea search", "weekly", limit)


def market_history() -> Health:
    """Prices and funding of nearly every live coin must be recent and without holes."""
    now, day = int(time.time() * 1000), DAY_MS
    end = now - settings()["health"]["max_candle_age_hours"] * HOUR_MS
    db = sqlite3.connect(f"file:{config.MARKET_DB}?mode=ro", uri=True)
    found = coverage.problems(db, end - 60 * day, end)
    db.close()
    return Health("Price history", not found, "; ".join(found) or "nearly every live coin is up to date")


def benchmark() -> Health:
    db = sqlite3.connect(f"file:{config.MARKET_DB}?mode=ro", uri=True)
    last = db.execute("SELECT MAX(t) FROM benchmark").fetchone()[0] or 0
    db.close()
    age = time.time() - last / 1000
    return Health("S&P 500 data", recent(age, settings()["health"]["max_benchmark_age_days"] * 86400),
                  f"last close is for {config.iso(last)[:10]}")


def refused_orders() -> Health:
    """Many refusals mean stale or dead markets: the strategy is not really being tested."""
    db = records.connect()
    since = int(time.time() * 1000) - DAY_MS
    total, refused = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(status='refused'),0) FROM orders WHERE t>?", (since,)
    ).fetchone()
    db.close()
    return Health("Paper orders", total < 10 or refused / total <= 0.5,
                  f"{total} attempts in 24 hours, {refused} refused")


def paper_records() -> Health:
    """Every account the trial log knows must still be there, and at least one must be running."""
    db = records.connect()
    known = {a["strategy"]: a["status"] for a in records.accounts(db)}
    db.close()
    lost = {e["strategy"] for e in ledger.of_kind("paper_start")} - set(known)
    active = sum(s == ACTIVE for s in known.values())
    if lost:
        return Health("Paper accounts", False, f"records are gone for {', '.join(sorted(lost))}")
    if stuck := [n for n, v in judge.labels().items() if v["label"] == judge.PASSED_HISTORY]:
        return Health("Paper accounts", False, f"{', '.join(stuck)} passed history but is not paper trading")
    return Health("Paper accounts", active > 0, f"{active} running, {len(known) - active} stopped")


def missed_decisions() -> Health:
    """Every active account must have decided in time on nearly every bar of the last two days."""
    db, step = records.connect(), config.bar_ms()
    now = int(time.time() * 1000)
    last = (now - settings()["paper"]["signal_grace_seconds"] * 1000) // step * step - step
    missing = []
    for account in records.accounts(db, ACTIVE):
        first = max(account["started"] // step * step, last - 11 * step)
        made = db.execute("SELECT COUNT(*) FROM decisions WHERE strategy=? AND bar BETWEEN ? AND ? "
                          "AND status='on time'",
                          (account["strategy"], first, last)).fetchone()[0]
        due = max(0, (last - first) // step + 1)
        if due - made > 1:
            missing.append(f"{account['strategy']} missed or was late for {due - made} of {due}")
    db.close()
    return Health("Paper decisions", not missing, "; ".join(missing) or "none missed")


def trial_log() -> Health:
    try:
        entries = len(ledger.read())
        return Health("Trial log", entries > 0, f"{entries} entries, hash chain intact")
    except (ledger.Tampered, KeyError, ValueError) as e:
        return Health("Trial log", False, str(e))


def disk() -> Health:
    free = shutil.disk_usage(config.VAR).free / 1e9
    return Health("Disk space", free >= settings()["health"]["min_free_disk_gb"], f"{free:.0f} GB free")


def matches_repository() -> Health:
    """The running code must be exactly what is on GitHub (compared at the last daily fetch).

    Newer tests or documents on GitHub change nothing here, so they are no reason for an alarm.
    """
    name = "Code matches GitHub"
    if changed := git("status", "--porcelain"):
        return Health(name, False, f"{len(changed.splitlines())} files differ")
    head, remote = git("rev-parse", "HEAD"), git("rev-parse", "origin/main")
    if head != remote and git("diff", "--name-only", head, remote, "--", *INSTALLED):
        return Health(name, False, f"this is {head[:7]}, GitHub has {remote[:7]}; run deploy/install.sh")
    current = code_on_disk()
    old = [s for s in SERVICES if (beat := status.read(s)) and beat.get("code") != current]
    return Health(name, not old, f"{', '.join(old)} still runs older code" if old else f"running {head[:7]}")


def check() -> list[Health]:
    limit = settings()["health"]
    tests = [
        lambda: heartbeat("Live prices", "contexts", limit["max_context_age_seconds"]),
        lambda: heartbeat("Order books", "books", limit["max_book_age_seconds"]),
        lambda: heartbeat("Paper trader", "paper", limit["max_paper_heartbeat_age_seconds"]),
        paper_records,
        missed_decisions,
        refused_orders,
        market_history,
        benchmark,
        lambda: heartbeat("Daily job", "daily", limit["max_backup_age_hours"] * 3600),
        lambda: heartbeat("Backup to GitHub", "backup", limit["max_backup_age_hours"] * 3600),
        lambda: weekly_search(limit["max_weekly_age_days"] * 86400),
        trial_log,
        matches_repository,
        disk,
    ]
    out = []
    for test in tests:
        try:
            out.append(test())
        except Exception as e:  # a check that cannot run is a failed check, never a silent one
            out.append(Health(test.__name__.replace("_", " "), False, scrub(repr(e))[:200]))
    return out


if __name__ == "__main__":
    results = check()
    for r in results:
        print(f"{'ok ' if r.ok else 'BAD'} {r.name}: {r.detail}")
    raise SystemExit(not all(r.ok for r in results))
