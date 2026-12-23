"""The weekly job: search for new ideas, publish them to the repository, write the report, back up.

    python -m gauntlet.weekly             # the scheduled run
    python -m gauntlet.weekly --ideas 1   # a small trial run
"""

import argparse
import traceback

from gauntlet.data.client import single_instance
from gauntlet.engine import selfcheck
from gauntlet.report import backup, status, weekly
from gauntlet.repository import publish_ideas
from gauntlet.research import judge, pipeline


def search(count: int | None) -> str:
    """Returns a note for the health page."""
    if not judge.engine_is_proven() and not selfcheck.run():
        raise RuntimeError("the engine failed its own checks")
    result = pipeline.run(count)
    print(result)
    if result["ran"] and result["limited"]:
        return f"tested {len(result['results'])} ideas, {result['reason']}"
    if result["ran"] and result["reason"]:
        raise RuntimeError(result["reason"])
    if result["ran"]:
        return f"tested {len(result['results'])} ideas"
    if result["reason"].startswith("paused"):
        raise RuntimeError(result["reason"])  # the owner has to decide what happens next
    before = status.read("search")
    if before and not before["ok"]:
        raise RuntimeError(before["note"])
    return f"no search: {result['reason']}"


def run(count: int | None = None) -> None:
    failed, note = [], ""
    try:
        note = search(count)
        status.beat("search", note)
    except Exception as e:
        traceback.print_exc()
        status.beat("search", str(e)[:300], ok=False)  # stays until a search succeeds
        failed.append(f"idea search: {e}"[:300])
    for name, step in (("publishing ideas", publish_ideas), ("weekly report", weekly.write)):
        try:
            step()
        except Exception as e:
            traceback.print_exc()
            failed.append(f"{name}: {type(e).__name__}: {e}"[:200])
    status.beat("weekly", "; ".join(failed) or note, ok=not failed)
    backup.run()
    if failed:
        raise SystemExit("; ".join(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ideas", type=int)
    with single_instance("weekly"):
        run(parser.parse_args().ideas)
