"""Heartbeats: each service says when it last did real work. Health checks read the age."""

import json
import time

from gauntlet.config import STATUS_DIR, scrub
from gauntlet.repository import running_code


def now() -> float:
    return time.time()


def beat(name: str, note: str = "", ok: bool = True) -> None:
    STATUS_DIR.mkdir(parents=True, exist_ok=True)
    partial = STATUS_DIR / f"{name}.partial"
    partial.write_text(json.dumps({"t": now(), "note": scrub(note), "ok": ok, "code": running_code()}))
    partial.rename(STATUS_DIR / f"{name}.json")


def read(name: str) -> dict | None:
    try:
        return json.loads((STATUS_DIR / f"{name}.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
