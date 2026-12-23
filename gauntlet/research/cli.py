"""Judge a strategy by hand. The weekly search uses the same functions.

    python -m gauntlet.research.cli seal                     # lock the locked slice away, once
    python -m gauntlet.research.cli develop NAME             # development test and attacks (logged)
    python -m gauntlet.research.cli critic NAME FILE [--fatal]   # record the case against it
    python -m gauntlet.research.cli locked NAME              # the one look at the locked slice (logged)
    python -m gauntlet.research.cli log                      # print the trial log in short
    python -m gauntlet.research.cli resume                   # let the idea search go on after a pause
"""

import json
import sys
from pathlib import Path

from gauntlet.config import iso
from gauntlet.data import coverage, store, vault
from gauntlet.research import judge, ledger, strategies


def show_result(name: str, kinds: tuple[str, ...]) -> None:
    trial = strategies.trial_id(strategies.load(name))
    for e in ledger.read():
        if e.get("trial") == trial and e["kind"] in kinds:
            print(e["kind"], json.dumps(e.get("summary", {}), indent=1))
            for c in e.get("checks", []):
                print("  PASS" if c["passed"] else "  FAIL", c["name"], c["value"], "limit", c["limit"])
    print(judge.labels()[name]["label"], "-", judge.labels()[name]["reason"])


def print_log() -> None:
    for e in ledger.read():
        about = e.get("strategy") or e.get("note") or e.get("engine") or ""
        result = e.get("label") or (f"passed={e['passed']}" if "passed" in e else "")
        print(e["n"], iso(e["t"]), e["kind"], about, result, e.get("reason", "")[:120])


def main(arguments: list[str]) -> None:
    match arguments:
        case ["seal"]:
            if missing := coverage.whole_history(store.connect()):
                raise SystemExit("not sealing, history is incomplete:\n" + "\n".join(missing))
            print(ledger.append("vault_sealed", fingerprint=vault.seal())["fingerprint"])
        case ["develop", name]:
            judge.test_development(strategies.load(name))
            show_result(name, ("development_result", "attack_result"))
        case ["critic", name, file, *flags] if flags in ([], ["--fatal"]):
            judge.record_critic(strategies.load(name), bool(flags), Path(file).read_text().strip())
        case ["locked", name]:
            judge.look_at_locked(strategies.load(name))
            show_result(name, ("locked_result",))
        case ["log"]:
            print_log()
        case ["resume"]:
            ledger.append("resume")
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
