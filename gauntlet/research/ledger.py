"""The permanent log of every attempt.

One JSON object per line, append-only. Each entry contains the hash of the one before it, so
editing or deleting any line breaks the chain. A second file remembers how long the log was, so that
cutting off its end shows too. The daily backup pushes the log to GitHub.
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


def _head(path: Path) -> Path:
    return path.with_suffix(".head")


def _complete_lines(path: Path) -> list[str]:
    """Every entry ends with a newline. Text after the last one is a write cut short by a crash."""
    text = path.read_text() if path.exists() else ""
    return text[: text.rfind("\n") + 1].splitlines()


def read(path: Path | None = None) -> list[dict]:
    """All entries, after checking that none was changed or removed."""
    path = path or config.LEDGER
    # The head is read first: an entry added in between makes the log longer than the head, never shorter.
    head = _head(path).read_text().split() if _head(path).exists() else None
    entries, previous = [], GENESIS
    for number, line in enumerate(_complete_lines(path), 1):
        try:
            entry = json.loads(line)
        except ValueError as e:
            raise Tampered(f"{path.name} line {number} is damaged") from e
        if entry["prev"] != previous or entry["hash"] != _digest(entry):
            raise Tampered(f"{path.name} line {number} does not match the hash chain")
        previous = entry["hash"]
        entries.append(entry)
    if head is None and len(entries) > 1:
        raise Tampered(f"{_head(path).name} is missing, so nobody can tell whether the log is complete")
    if head is not None:
        if len(head) != 2 or not head[0].isdecimal() or int(head[0]) < 1:
            raise Tampered(f"{_head(path).name} is damaged, so nobody can tell whether the log is complete")
        count, last = head
        if len(entries) < int(count) or entries[int(count) - 1]["hash"] != last:
            raise Tampered(f"{path.name} is shorter than it was")
    return entries


def _plain(value):
    """Numpy numbers and truth values as ordinary ones."""
    return value.item()


def append(kind: str, path: Path | None = None, **data) -> dict:
    path = path or config.LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        entries = read(path)
        f.truncate(sum(len(line.encode()) + 1 for line in _complete_lines(path)))
        entry = {
            "n": len(entries) + 1,
            "t": int(time.time() * 1000),
            "kind": kind,
            **data,
            "prev": entries[-1]["hash"] if entries else GENESIS,
        }
        entry = json.loads(json.dumps(entry, sort_keys=True, default=_plain))
        entry["hash"] = _digest(entry)
        f.write(json.dumps(entry, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
        fresh = _head(path).with_suffix(".head.new")
        with open(fresh, "w") as h:
            h.write(f"{entry['n']} {entry['hash']}")
            h.flush()
            os.fsync(h.fileno())
        fresh.replace(_head(path))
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
