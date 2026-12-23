"""Is everything running on fresh data? Read by the dashboard, the backup and the watchdog.

    python -m gauntlet.report.health     # prints every check; exit code 1 if any fails
"""

import shutil
import sqlite3
import subprocess
import time
from dataclasses import asdict, dataclass

from gauntlet import config
from gauntlet.config import DAY_MS, HOUR_MS, settings
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE
from gauntlet.report import status
from gauntlet.research import ledger


@dataclass
class Health:
    name: str
    ok: bool
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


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
    ok = beat["ok"] and age <= limit
    return Health(label, ok, f"{'last ran' if beat['ok'] else 'failed'} {ago(age)}. {beat['note']}".strip())


def candles() -> Health:
    db = sqlite3.connect(f"file:{config.MARKET_DB}?mode=ro", uri=True)
    last = db.execute("SELECT MAX(t) FROM candles WHERE coin='BTC' AND bar='4h'").fetchone()[0] or 0
    db.close()
    age = time.time() * 1000 - last - config.bar_ms()
    return Health("Price history", age <= settings()["health"]["max_candle_age_hours"] * HOUR_MS,
                  f"last bar closed {ago(age / 1000)}")


def benchmark() -> Health:
    db = sqlite3.connect(f"file:{config.MARKET_DB}?mode=ro", uri=True)
    last = db.execute("SELECT MAX(t) FROM benchmark").fetchone()[0] or 0
    db.close()
    age = time.time() * 1000 - last
    return Health("S&P 500 data", age <= settings()["health"]["max_benchmark_age_days"] * DAY_MS,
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


def missed_decisions() -> Health:
    """Every active account must have decided on nearly every bar of the last two days."""
    db, step = records.connect(), config.bar_ms()
    now = int(time.time() * 1000)
    last = (now - settings()["paper"]["signal_grace_seconds"] * 1000) // step * step - step
    missing = []
    for account in records.accounts(db, ACTIVE):
        first = max(account["started"] // step * step, last - 11 * step)
        made = db.execute("SELECT COUNT(*) FROM decisions WHERE strategy=? AND bar BETWEEN ? AND ?",
                          (account["strategy"], first, last)).fetchone()[0]
        due = max(0, (last - first) // step + 1)
        if due - made > 1:
            missing.append(f"{account['strategy']} missed {due - made} of {due}")
    db.close()
    return Health("Paper decisions", not missing, "; ".join(missing) or "none missed")


def trial_log() -> Health:
    try:
        return Health("Trial log", True, f"{len(ledger.read())} entries, hash chain intact")
    except (ledger.Tampered, KeyError, ValueError) as e:
        return Health("Trial log", False, str(e))


def disk() -> Health:
    free = shutil.disk_usage(config.VAR).free / 1e9
    return Health("Disk space", free >= settings()["health"]["min_free_disk_gb"], f"{free:.0f} GB free")


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=config.REPO, capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[:200])
    return done.stdout.strip()


def matches_repository() -> Health:
    """The running code must be exactly what is on GitHub (compared at the last daily fetch)."""
    try:
        changed = git("status", "--porcelain")
        head, remote = git("rev-parse", "HEAD"), git("rev-parse", "origin/main")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        return Health("Code matches GitHub", False, str(e))
    if changed:
        return Health("Code matches GitHub", False, f"{len(changed.splitlines())} files differ")
    return Health("Code matches GitHub", head == remote, f"running {head[:7]}, GitHub has {remote[:7]}")


def check() -> list[Health]:
    limit = settings()["health"]
    tests = [
        lambda: heartbeat("Live prices", "contexts", limit["max_context_age_seconds"]),
        lambda: heartbeat("Order books", "books", limit["max_book_age_seconds"]),
        lambda: heartbeat("Paper trader", "paper", limit["max_paper_heartbeat_age_seconds"]),
        missed_decisions,
        refused_orders,
        candles,
        benchmark,
        lambda: heartbeat("Daily job", "daily", limit["max_backup_age_hours"] * 3600),
        lambda: heartbeat("Backup to GitHub", "backup", limit["max_backup_age_hours"] * 3600),
        lambda: heartbeat("Weekly idea search", "weekly", limit["max_weekly_age_days"] * 86400),
        trial_log,
        matches_repository,
        disk,
    ]
    out = []
    for test in tests:
        try:
            out.append(test())
        except Exception as e:  # a check that cannot run is a failed check, never a silent one
            out.append(Health(getattr(test, "__name__", "check").replace("_", " "), False, repr(e)[:200]))
    return out


if __name__ == "__main__":
    results = check()
    for r in results:
        print(f"{'ok ' if r.ok else 'BAD'} {r.name}: {r.detail}")
    raise SystemExit(not all(r.ok for r in results))
