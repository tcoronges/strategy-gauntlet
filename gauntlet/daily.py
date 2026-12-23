"""The daily job: update data, compare paper with backtest, judge forward tests, back up.

    python -m gauntlet.daily

A failing step does not stop the later ones; it is reported and turns the dashboard red.
"""

import traceback

from gauntlet.data import backfill
from gauntlet.data.client import single_instance
from gauntlet.paper import compare, forward
from gauntlet.report import backup
from gauntlet.report.status import beat
from gauntlet.repository import git

STEPS = (
    ("fetching from GitHub", lambda: git("fetch", "-q", "origin")),
    ("market data", backfill.run),
    ("paper comparison", compare.run),
    ("forward tests", forward.run),
)


def run() -> None:
    failed = []
    for name, step in STEPS:
        try:
            step()
        except Exception as e:
            traceback.print_exc()
            failed.append(f"{name}: {type(e).__name__}: {e}"[:200])
    beat("daily", "; ".join(failed) or "every step finished", ok=not failed)
    backup.run()
    if failed:
        raise SystemExit("; ".join(failed))


if __name__ == "__main__":
    with single_instance("daily"):
        run()
