"""Frozen pass/fail rules and the hashes that prove which rules and engine judged a result."""

import hashlib
import json
import tomllib
from functools import cache

from gauntlet.config import REPO, settings

FILE = REPO / "config" / "thresholds.toml"
JUDGING_CODE = ("gauntlet/engine", "gauntlet/data/panel.py", "gauntlet/data/store.py",
                "gauntlet/data/vault.py", "gauntlet/research/attacks.py", "gauntlet/research/gates.py",
                "gauntlet/research/judge.py", "gauntlet/research/ledger.py",
                "gauntlet/research/strategies.py", "gauntlet/research/thresholds.py", "config/costs.toml")
JUDGING_SETTINGS = ("data", "locked", "costs", "engine")


@cache
def load() -> dict:
    return tomllib.loads(FILE.read_text())


@cache
def rules_hash() -> str:
    return hashlib.sha256(FILE.read_bytes()).hexdigest()[:16]


@cache
def engine_hash() -> str:
    digest = hashlib.sha256()
    for name in JUDGING_CODE:
        path = REPO / name
        for file in sorted(path.glob("*.py")) if path.is_dir() else [path]:
            digest.update(str(file.relative_to(REPO)).encode() + file.read_bytes())
    chosen = {name: settings()[name] for name in JUDGING_SETTINGS}
    digest.update(json.dumps(chosen, sort_keys=True).encode())
    return digest.hexdigest()[:16]
