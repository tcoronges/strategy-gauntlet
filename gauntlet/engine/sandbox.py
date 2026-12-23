"""Run strategy code without trusting it.

Strategy files may be written by an AI, so they are checked against an allow-list (no imports, no
files, no network, no private attributes) and executed in a separate process with an empty
environment and hard limits on memory and time. The process receives arrays and returns weights.

A strategy file defines PARAMS (a dict of numbers) and weights(panel, p) -> array [bars, coins].
"""

import ast
import builtins
import math
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from gauntlet.config import HOUR_MS, bar_ms
from gauntlet.data.panel import Panel

MEMORY_BYTES = 1_200_000_000
CPU_SECONDS = 240

SAFE_BUILTINS = {
    name: getattr(builtins, name)
    for name in (
        "abs all any bool dict enumerate filter float int len list map max min pow range reversed round "
        "set sorted sum tuple zip ValueError"
    ).split()
}
MATH_NAMES = {"ceil", "e", "exp", "floor", "inf", "isfinite", "isnan", "log", "nan", "pi", "sqrt", "tanh"}
NUMPY_NAMES = set(
    "abs absolute add all any arange argmax argmin argpartition argsort array array_equal asarray "
    "average bincount bool bool_ broadcast_to ceil clip column_stack concatenate convolve corrcoef "
    "count_nonzero cov cross cumprod cumsum diff digitize divide dot dtype empty errstate "
    "expand_dims eye fill flatnonzero flip float32 float64 full full_like greater histogram hstack "
    "int32 int64 interp isinf less linspace log1p log2 logical_and logical_not "
    "logical_or maximum mean median minimum mod multiply nan_to_num nanargmax nanargmin "
    "nancumsum nanmax nanmean nanmedian nanmin nanpercentile nanquantile nanstd nansum nanvar "
    "ndim newaxis nonzero ones ones_like outer partition percentile polyfit power prod quantile rank "
    "ravel reciprocal repeat reshape roll searchsorted sign size sort square squeeze stack std "
    "subtract swapaxes take take_along_axis tile transpose tril triu unique var vstack where "
    "zeros zeros_like astype T shape reduce accumulate at tolist item flatten round sum min max".split()
)
OTHER_ATTRIBUTES = {"append", "pop", "items", "keys", "values", "get", "add", "discard", "remove", "extend",
                    "update", "clear", "copy", "index", "count", "insert"}
PANEL_FIELDS = ("open", "high", "low", "close", "volume", "premium", "premium_mean", "funding", "alive")
PANEL_NAMES = {*PANEL_FIELDS, "day_volume", "hour", "weekday", "btc", "eth", "shape"}
ALLOWED_ATTRIBUTES = NUMPY_NAMES | MATH_NAMES | OTHER_ATTRIBUTES | PANEL_NAMES
FORBIDDEN_NODES = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.Global,
                   ast.Nonlocal, ast.Try, ast.With, ast.AsyncWith, ast.Yield, ast.YieldFrom, ast.Delete)


class UnsafeCode(ValueError):
    pass


class StrategyError(RuntimeError):
    pass


class View:
    """What a strategy is allowed to see. No coin names and no calendar dates."""

    def __init__(self, arrays: dict):
        for name in (*PANEL_FIELDS, "day_volume", "hour", "weekday"):
            setattr(self, name, arrays[name])
        self.btc, self.eth = int(arrays["btc"]), int(arrays["eth"])
        self.shape = self.close.shape


def check_code(code: str) -> ast.Module:
    """Raise UnsafeCode unless every construct in the file is on the allow-list."""
    tree = ast.parse(code)
    for node in ast.walk(tree):
        where = f"line {getattr(node, 'lineno', '?')}"
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeCode(f"{where}: {type(node).__name__} is not allowed")
        if isinstance(node, ast.Attribute) and node.attr not in ALLOWED_ATTRIBUTES:
            raise UnsafeCode(f"{where}: attribute .{node.attr} is not allowed")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise UnsafeCode(f"{where}: name {node.id} is not allowed")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            raise UnsafeCode(f"{where}: suspicious string")
    for node in tree.body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not (docstring or isinstance(node, (ast.FunctionDef, ast.Assign))):
            raise UnsafeCode(f"line {node.lineno}: only constants and functions are allowed at the top level")
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if "weights" not in names:
        raise UnsafeCode("the file must define weights(panel, p)")
    read_params(code)
    return tree


def read_params(code: str) -> dict[str, float]:
    """The PARAMS dict, read without running the code."""
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PARAMS":
            params = ast.literal_eval(node.value)
            if all(isinstance(k, str) and type(v) in (int, float) for k, v in params.items()):
                return params
            raise UnsafeCode("PARAMS may only contain numbers")
    raise UnsafeCode("the file must define PARAMS")


def view_arrays(panel: Panel) -> dict:
    hours = panel.t // HOUR_MS + bar_ms() // HOUR_MS  # hour at which the bar closes
    index = {c: panel.coins.index(c) if c in panel.coins else -1 for c in ("BTC", "ETH")}
    return {
        **{name: getattr(panel, name) for name in PANEL_FIELDS},
        "day_volume": panel.day_volume(),
        "hour": hours % 24,
        "weekday": (hours // 24 + 3) % 7,  # Monday is 0
        "btc": index["BTC"],
        "eth": index["ETH"],
    }


def _limit_resources() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    if sys.platform == "linux":  # macOS does not support an address-space limit
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))


def run_strategy(code: str, params: dict, panel: Panel) -> np.ndarray:
    """Check the code, run it in a separate process, return its target weights."""
    check_code(code)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        np.savez(work / "in.npz", **view_arrays(panel))
        (work / "strategy.py").write_text(code)
        (work / "params.txt").write_text(repr(params))
        try:
            done = subprocess.run(
                [sys.executable, "-I", "-m", "gauntlet.engine.sandbox", folder],
                env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
                cwd=folder, capture_output=True, text=True,
                timeout=CPU_SECONDS * 2, preexec_fn=_limit_resources,
            )
        except subprocess.TimeoutExpired as e:
            raise StrategyError("timed out") from e
        if done.returncode != 0:
            tail = done.stderr.strip().splitlines()[-1:] or [f"exit code {done.returncode}"]
            raise StrategyError(tail[0][:500])
        weights = np.load(work / "out.npy")
    if weights.shape != panel.shape:
        raise StrategyError(f"weights have shape {weights.shape}, expected {panel.shape}")
    return weights


def _child(folder: str) -> None:
    work = Path(folder)
    code = (work / "strategy.py").read_text()
    arrays = dict(np.load(work / "in.npz"))
    for a in arrays.values():
        a.setflags(write=False)
    scope = {"__builtins__": SAFE_BUILTINS, "np": np, "math": math}
    exec(compile(check_code(code), "strategy.py", "exec"), scope)
    params = ast.literal_eval((work / "params.txt").read_text())
    result = np.asarray(scope["weights"](View(arrays), params), dtype=np.float64)
    np.save(work / "out.npy", result)


if __name__ == "__main__":
    _child(sys.argv[1])
