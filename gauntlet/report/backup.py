"""Push the trial log, paper records and reports to the `records` branch on GitHub every day.

Records are written as text so that any change to the past is visible in the git history. The
watchdog workflow on GitHub reads status.json from the same branch and fails if it is old or bad.

    python -m gauntlet.report.backup
"""

import json
import shutil
import subprocess

from gauntlet import config
from gauntlet.paper import db as records
from gauntlet.report import health, status

FOLDER = config.VAR / "backup"
BRANCH = "records"
TABLES = ("accounts", "positions", "goals", "decisions", "orders", "funding_paid", "trades", "equity",
          "comparisons")


class BackupError(RuntimeError):
    pass


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=FOLDER, capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise BackupError(f"git {arguments[0]}: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def prepare() -> None:
    """A separate clone that holds only the records branch."""
    if (FOLDER / ".git").exists():
        return
    remote = health.git("remote", "get-url", "origin")
    FOLDER.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", BRANCH)
    git("remote", "add", "origin", remote)
    git("config", "user.name", "strategy-gauntlet")
    git("config", "user.email", "strategy-gauntlet@localhost")
    if git("ls-remote", "--heads", "origin", BRANCH):
        git("fetch", "-q", "origin", BRANCH)
        git("reset", "-q", "--hard", f"origin/{BRANCH}")


def check_log_only_grew() -> None:
    """Refuse to overwrite a longer or different log that is already backed up."""
    saved = FOLDER / "ledger.jsonl"
    if saved.exists() and not config.LEDGER.read_text().startswith(saved.read_text()):
        raise BackupError("the trial log no longer starts with the backed-up copy")


def export_paper() -> None:
    (FOLDER / "paper").mkdir(exist_ok=True)
    db = records.connect()
    for table in TABLES:
        rows = db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        lines = (json.dumps(dict(r), separators=(",", ":")) for r in rows)
        (FOLDER / "paper" / f"{table}.jsonl").write_text("".join(line + "\n" for line in lines))
    db.close()


def run() -> None:
    try:
        prepare()
        if config.LEDGER.exists():
            check_log_only_grew()
            shutil.copy(config.LEDGER, FOLDER / "ledger.jsonl")
        export_paper()
        if config.REPORTS_DIR.exists():
            shutil.copytree(config.REPORTS_DIR, FOLDER / "reports", dirs_exist_ok=True)
        checks = [h.as_dict() for h in health.check() if h.name != "Backup to GitHub"]
        state = {"t": status.now(), "ok": all(c["ok"] for c in checks), "health": checks}
        (FOLDER / "status.json").write_text(json.dumps(state, indent=1) + "\n")
        git("add", "-A")
        git("commit", "-q", "-m", f"Records for {config.iso(state['t'] * 1000)[:10]}")
        git("push", "-q", "origin", BRANCH)
    except (BackupError, OSError, subprocess.TimeoutExpired) as e:
        status.beat("backup", str(e), ok=False)
        raise
    status.beat("backup", "trial log, paper records and reports pushed")


if __name__ == "__main__":
    run()
