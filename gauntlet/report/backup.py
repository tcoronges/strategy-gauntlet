"""Push the trial log, paper records and reports to the `records` branch on GitHub every day.

Records are written as text so that any change to the past is visible in the git history. The
watchdog workflow on GitHub reads status.json from the same branch and fails if it is old or bad.

    python -m gauntlet.report.backup
"""

import json
import shutil

from gauntlet import config
from gauntlet.data.client import single_instance
from gauntlet.paper import db as records
from gauntlet.report import health, status
from gauntlet.repository import GitError, git

FOLDER = config.VAR / "backup"
BRANCH = "records"
GROWING = ("accounts", "decisions", "orders", "funding_paid", "trades", "equity", "comparisons")
CURRENT = ("positions", "goals")


class BackupError(RuntimeError):
    pass


def clone() -> None:
    """A separate clone that holds only the records branch, replacing one that a crash has damaged."""
    remote, fresh = git("remote", "get-url", "origin"), FOLDER.with_name("backup.new")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    git("init", "-q", "-b", BRANCH, folder=fresh)
    git("remote", "add", "origin", remote, folder=fresh)
    git("config", "user.name", "strategy-gauntlet", folder=fresh)
    git("config", "user.email", "strategy-gauntlet@localhost", folder=fresh)
    if git("ls-remote", "--heads", "origin", BRANCH, folder=fresh):
        git("fetch", "-q", "origin", BRANCH, folder=fresh)
        git("reset", "-q", "--hard", f"origin/{BRANCH}", folder=fresh)
    old = FOLDER.with_name("backup.old")
    shutil.rmtree(old, ignore_errors=True)
    if FOLDER.exists():
        FOLDER.rename(old)
    fresh.rename(FOLDER)


def save_log() -> None:
    """Copy the complete lines of the trial log. It may only ever have grown."""
    saved = FOLDER / "ledger.jsonl"
    text = config.LEDGER.read_text() if config.LEDGER.exists() else ""
    text = text[: text.rfind("\n") + 1]
    if saved.exists() and not text.startswith(saved.read_text()):
        raise BackupError("the trial log no longer starts with the backed-up copy")
    if text:
        saved.write_text(text)
        last = json.loads(text.splitlines()[-1])
        (FOLDER / "ledger.head").write_text(f"{last['n']} {last['hash']}")


def save_paper() -> None:
    folder = FOLDER / "paper"
    folder.mkdir(exist_ok=True)
    db = records.connect()
    for table in (*GROWING, *CURRENT):
        rows = db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        file = folder / f"{table}.jsonl"
        if table in GROWING and file.exists() and len(file.read_text().splitlines()) > len(rows):
            raise BackupError(f"paper records are missing from {table}; the backed-up copy is kept")
        lines = (json.dumps(dict(r), separators=(",", ":")) for r in rows)
        file.write_text("".join(line + "\n" for line in lines))
    db.close()


def push() -> None:
    save_log()
    save_paper()
    if config.REPORTS_DIR.exists():
        shutil.copytree(config.REPORTS_DIR, FOLDER / "reports", dirs_exist_ok=True)
    checks = [h.as_dict() for h in health.check() if h.name != "Backup to GitHub"]
    state = {"t": status.now(), "ok": all(c["ok"] for c in checks), "health": checks}
    (FOLDER / "status.json").write_text(json.dumps(state, indent=1) + "\n")
    git("add", "-A", folder=FOLDER)
    git("commit", "-q", "-m", f"Records for {config.iso(int(state['t'] * 1000))[:10]}", folder=FOLDER)
    git("push", "-q", "origin", BRANCH, folder=FOLDER)


def run() -> None:
    with single_instance("backup", wait=True):
        try:
            if not (FOLDER / ".git").exists():
                clone()
            try:
                push()
            except GitError:  # a lock or a broken object left by a crash; the clone checks the network too
                clone()
                push()
        except Exception as e:
            status.beat("backup", f"{type(e).__name__}: {e}"[:300], ok=False)
            raise
        status.beat("backup", "trial log, paper records and reports pushed")


if __name__ == "__main__":
    run()
