"""The permanent log of every attempt.

One JSON object per line, append-only. Each entry contains the hash of the one before it, so
editing or deleting any line breaks the chain. The daily backup pushes it to GitHub.
"""

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from gauntlet import config

GENESIS = "0" * 64


class Tampered(RuntimeError):
    pass


def _digest(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def read(path: Path | None = None) -> list[dict]:
    """All entries, after checking that none was changed or removed."""
    path = path or config.LEDGER
    if not path.exists():
        return []
    entries, previous = [], GENESIS
    for number, line in enumerate(path.read_text().splitlines(), 1):
        entry = json.loads(line)
        if entry["prev"] != previous or entry["hash"] != _digest(entry):
            raise Tampered(f"{path.name} line {number} does not match the hash chain")
        previous = entry["hash"]
        entries.append(entry)
    return entries


def append(kind: str, path: Path | None = None, **data) -> dict:
    path = path or config.LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        entries = read(path)
        entry = {
            "n": len(entries) + 1,
            "t": int(time.time() * 1000),
            "kind": kind,
            **data,
            "prev": entries[-1]["hash"] if entries else GENESIS,
        }
        entry = json.loads(json.dumps(entry, sort_keys=True))
        entry["hash"] = _digest(entry)
        f.write(json.dumps(entry, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return entry


def of_kind(kind: str, entries: list[dict] | None = None) -> list[dict]:
    return [e for e in (read() if entries is None else entries) if e["kind"] == kind]


def attempts(entries: list[dict] | None = None) -> int:
    """How many different things have been tried, including work done before this project."""
    entries = read() if entries is None else entries
    earlier = sum(e["attempts"] for e in of_kind("earlier_work", entries))
    return earlier + len({e["trial"] for e in of_kind("trial", entries)})


def locked_looks(entries: list[dict] | None = None) -> int:
    return len(of_kind("locked_look_opened", entries))
