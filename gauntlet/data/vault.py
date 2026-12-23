"""The locked slice of history.

`seal` physically moves the locked rows out of the market database into a separate file, so
ordinary tests cannot read them even by mistake. Only `gauntlet.research.judge` opens the vault,
and it writes the look to the trial log first.
"""

import hashlib
import sqlite3

from gauntlet.config import VAULT_DB, locked_range
from gauntlet.data import store

TABLES = ("candles", "funding", "benchmark")


def is_sealed() -> bool:
    return VAULT_DB.exists()


def fingerprint() -> str:
    """Hash of the locked contents (not the file, whose bytes SQLite may rearrange)."""
    db = sqlite3.connect(f"file:{VAULT_DB}?mode=ro", uri=True)
    digest = hashlib.sha256()
    keys = {"candles": "coin,bar,t", "funding": "coin,t", "benchmark": "t"}
    for table in TABLES:
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {keys[table]}"):
            digest.update(repr(row).encode())
    db.close()
    return digest.hexdigest()


def seal() -> str:
    """Move the locked rows into the vault. Runs once; returns the fingerprint."""
    if is_sealed():
        raise SystemExit("the vault is already sealed")
    start, end = locked_range()
    VAULT_DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = VAULT_DB.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    vault = store.connect(partial)
    vault.execute("PRAGMA journal_mode=DELETE")
    vault.close()
    db = store.connect()
    db.execute("ATTACH ? AS vault", (str(partial),))
    for table in TABLES:
        db.execute(f"INSERT INTO vault.{table} SELECT * FROM {table} WHERE t>=? AND t<?", (start, end))
        db.execute(f"DELETE FROM main.{table} WHERE t>=? AND t<?", (start, end))
    db.commit()
    db.execute("DETACH vault")
    db.execute("VACUUM")
    db.close()
    partial.chmod(0o400)
    partial.rename(VAULT_DB)
    return fingerprint()
