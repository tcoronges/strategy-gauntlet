"""The weekly job: search for new ideas, publish them to the repository, write the report, back up.

    python -m gauntlet.weekly             # the scheduled run
    python -m gauntlet.weekly --ideas 1   # a small trial run
"""

import argparse
import traceback

from gauntlet.data.client import single_instance
from gauntlet.engine import selfcheck
from gauntlet.report import backup, health, weekly
from gauntlet.report.status import beat
from gauntlet.research import judge, pipeline


def publish() -> None:
    """Commit new idea folders and push them, so that GitHub always matches what runs here."""
    if not health.git("status", "--porcelain", "strategies"):
        return
    health.git("add", "strategies")
    health.git("commit", "-q", "-m", "Add this week's tested ideas", "--", "strategies")
    health.git("fetch", "-q", "origin")
    health.git("rebase", "-q", "origin/main")
    health.git("push", "-q", "origin", "HEAD:main")


def search(count: int | None) -> None:
    if not judge.engine_is_proven() and not selfcheck.run():
        raise RuntimeError("the engine failed its own checks")
    result = pipeline.run(count)
    print(result)
    if result["ran"] and result["reason"]:
        raise RuntimeError(result["reason"])


def run(count: int | None = None) -> None:
    failed = []
    for name, step in (
        ("idea search", lambda: search(count)),
        ("publishing ideas", publish),
        ("weekly report", weekly.write),
    ):
        try:
            step()
        except Exception as e:
            traceback.print_exc()
            failed.append(f"{name}: {type(e).__name__}: {e}"[:200])
    beat("weekly", "; ".join(failed) or "every step finished", ok=not failed)
    backup.run()
    if failed:
        raise SystemExit("; ".join(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ideas", type=int)
    with single_instance("weekly"):
        run(parser.parse_args().ideas)
