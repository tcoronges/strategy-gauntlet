"""Find strategies on disk. Each lives in strategies/<name>/ as strategy.py plus RULES.md."""

import ast
import hashlib
import json
from dataclasses import dataclass

from gauntlet.config import REPO
from gauntlet.engine.sandbox import read_params

FOLDER = REPO / "strategies"


@dataclass(frozen=True)
class Strategy:
    name: str
    code: str
    rules: str

    @property
    def params(self) -> dict:
        return read_params(self.code)

    @property
    def fingerprint(self) -> str:
        """Changes when the code or any parameter changes, but not with comments or layout."""
        tree = ast.parse(self.code)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef)) and ast.get_docstring(node) is not None:
                node.body = node.body[1:]
        return hashlib.sha256(ast.dump(tree).encode()).hexdigest()[:16]


def load(name: str) -> Strategy:
    folder = FOLDER / name
    return Strategy(name, (folder / "strategy.py").read_text(), (folder / "RULES.md").read_text())


def names() -> list[str]:
    return sorted(p.parent.name for p in FOLDER.glob("*/strategy.py"))


def trial_id(strategy: Strategy) -> str:
    body = json.dumps([strategy.name, strategy.fingerprint])
    return hashlib.sha256(body.encode()).hexdigest()[:16]
