"""How much of the owner's Claude limits this machine uses, kept apart from what the owner uses.

A subscription has a 5-hour and a weekly limit, shared by everything on the account. Claude Code reports how
full both are with every answer. The machine reads that before each question, and counts the rise since its
run began as its own. The owner working at the same moment is counted too, so the machine can stop too early
but never too late. If the numbers cannot be read, no AI is used.
"""

import json
from dataclasses import dataclass, field

from gauntlet.config import settings

WINDOWS = {"five_hour": "5-hour", "seven_day": "weekly"}
SAME_WINDOW_SECONDS = 1800
FIRST_GUESS = {"five_hour": 0.05, "seven_day": 0.01}  # what one question may take, before any was measured


class LimitReached(RuntimeError):
    """The machine has had its share. That is not a fault."""


class Unreadable(RuntimeError):
    pass


def read(events: list[dict]) -> dict[str, dict]:
    """The last report of both limits: {window: {"used": 0 to 1, "resets": unix seconds}}."""
    reports = [e["rate_limit_info"] for e in events if e.get("type") == "rate_limit_event"]
    if not reports:
        raise Unreadable("Claude did not report its usage limits")
    last = reports[-1]
    if last.get("isUsingOverage"):
        raise LimitReached("the account has run out and is using paid extra usage")
    try:
        return {w: {"used": float(last["unifiedWindows"][w]["utilization"]),
                    "resets": int(last["unifiedWindows"][w]["resetsAt"])} for w in WINDOWS}
    except (KeyError, TypeError, ValueError) as e:
        raise Unreadable(f"Claude reported its usage limits in an unknown form: {e!r}") from e


def same_window(a: float, b: float) -> bool:
    return abs(a - b) < SAME_WINDOW_SECONDS


@dataclass
class Meter:
    start: dict[str, dict]
    earlier_runs: list[dict] = field(default_factory=list)   # what `as_dict` returned for earlier runs

    def __post_init__(self):
        self.now = self.start
        self.largest = dict(FIRST_GUESS)

    def this_run(self, window: str) -> float:
        """The rise since the run began. In a window that began later, everything counts."""
        first, now = self.start[window], self.now[window]
        before = first["used"] if same_window(first["resets"], now["resets"]) else 0.0
        return max(now["used"] - before, 0.0)

    def share(self, window: str) -> float:
        """This run plus earlier runs inside the same window."""
        resets = self.now[window]["resets"]
        earlier = sum(run[window]["share"] for run in self.earlier_runs
                      if window in run and same_window(run[window]["resets"], resets))
        return earlier + self.this_run(window)

    def update(self, now: dict[str, dict]) -> None:
        for w in WINDOWS:
            if same_window(now[w]["resets"], self.now[w]["resets"]):
                self.largest[w] = max(self.largest[w], now[w]["used"] - self.now[w]["used"])
        self.now = now

    def require_room(self) -> None:
        """Refuse the next question if one as large as the largest so far could cross a limit."""
        cfg = settings()["research"]
        for w, name in WINDOWS.items():
            if self.share(w) + self.largest[w] > cfg["max_share_of_limits"]:
                raise LimitReached(f"the machine has used {self.share(w):.0%} of the {name} Claude limit")
            if self.now[w]["used"] + self.largest[w] > 1 - cfg["keep_free_for_owner"]:
                raise LimitReached(f"the {name} Claude limit is {self.now[w]['used']:.0%} full, "
                                   "and the rest is kept for the owner")

    def as_dict(self) -> dict:
        return {w: {"share": round(self.this_run(w), 4), "resets": self.now[w]["resets"]} for w in WINDOWS}


def parse_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events
