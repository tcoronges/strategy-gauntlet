"""Frozen pass/fail rules and the hashes that prove which rules and engine judged a result."""

import hashlib
import tomllib
from functools import cache

from gauntlet.config import REPO

FILE = REPO / "config" / "thresholds.toml"
JUDGING_CODE = ("gauntlet/engine", "gauntlet/data/panel.py", "gauntlet/research/gates.py",
                "gauntlet/research/attacks.py", "config/costs.toml")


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
            digest.update(file.name.encode() + file.read_bytes())
    return digest.hexdigest()[:16]
