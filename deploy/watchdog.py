"""Run by GitHub twice a day, away from the Mac mini. Fails, which sends an email, if the machine is
silent or reports a problem.

    python deploy/watchdog.py status.json
"""

import json
import sys
import time

MAX_AGE_HOURS = 14      # two of the six-hourly backups missed


def problems(state: dict, now: float) -> list[str]:
    age = (now - state["t"]) / 3600
    out = [f"the last backup is {age:.0f} hours old"] if not -1 <= age <= MAX_AGE_HOURS else []
    return out + [f"{h['name']}: {h['detail']}" for h in state["health"] if not h["ok"]]


if __name__ == "__main__":
    with open(sys.argv[1]) as f:
        found = problems(json.load(f), time.time())
    print("\n".join(found) or "the machine is healthy")
    raise SystemExit(bool(found))
