"""Run strategy code without trusting it.

Strategy files may be written by an AI, so they are checked against an allow-list (no imports, no
files, no network, no private attributes) and executed in a separate process with an empty
environment, hard limits on memory and time, and the operating-system walls in confine.py. The
process receives arrays and returns weights.

A strategy file defines PARAMS (a dict of numbers) and weights(panel, p) -> array [bars, coins].
"""

import ast
import builtins
import hashlib
import importlib
import math
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from gauntlet.config import HOUR_MS, bar_ms
from gauntlet.data.panel import Panel
from gauntlet.engine import confine

MEMORY_BYTES = 900_000_000
FILE_BYTES = 100_000_000
CPU_SECONDS = 240
WALL_SECONDS = 480

SAFE_BUILTINS = {
    name: getattr(builtins, name)
    for name in (
        "abs all any bool enumerate filter float int len list map max min pow range reversed round "
        "set sorted sum tuple zip ValueError"
    ).split()
}
MATH_NAMES = {"ceil", "e", "exp", "floor", "inf", "isfinite", "isnan", "log", "nan", "pi", "sqrt", "tanh"}
NUMPY_NAMES = set(
    "abs absolute add all any arange argmax argmin argpartition argsort array array_equal asarray "
    "average bincount bool bool_ broadcast_to ceil clip column_stack concatenate convolve corrcoef "
    "count_nonzero cov cross cumprod cumsum diff digitize divide dot empty "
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
ALLOWED_NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign, ast.AugAssign, ast.For,
    ast.While, ast.If, ast.Expr, ast.Break, ast.Continue, ast.Pass, ast.Raise, ast.BoolOp, ast.boolop,
    ast.BinOp, ast.operator, ast.UnaryOp, ast.unaryop, ast.Lambda, ast.IfExp, ast.Dict, ast.Set,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension, ast.Compare, ast.cmpop,
    ast.Call, ast.keyword, ast.Constant, ast.Attribute, ast.Subscript, ast.Starred, ast.Name, ast.List,
    ast.Tuple, ast.Slice, ast.expr_context,
)


# Numbers that describe the data rather than a choice: indexes, halves, bars and hours in a day.
# Any other number must be in PARAMS, where the "nearby settings" attack can move it.
PLAIN_NUMBERS = {0, 0.5, 1, 2, 4, 6, 24, 100}
ARITHMETIC = (ast.Constant, ast.BinOp, ast.UnaryOp, ast.operator, ast.unaryop)
SLOW = (ast.Pow, ast.LShift)  # could take for ever to work out
OPTIONS = {"stable", "left", "right", "same", "valid", "full", "ij", "xy"}  # text that numpy options need
SMALLEST_CHOICE = 1e-6     # below this a number only avoids dividing by zero


class UnsafeCode(ValueError):
    pass


class StrategyError(RuntimeError):
    pass


def _import_for_numpy(name: str, *_):
    """numpy loads some of its own parts on first use, through the builtins of whoever called it.

    Strategy code cannot reach this: it may not contain imports or names that start with an underscore.
    """
    if name.split(".")[0] != "numpy":
        raise ImportError(f"{name} is not available")
    return importlib.import_module(name)


class View:
    """What a strategy is allowed to see. No coin names and no calendar dates."""

    def __init__(self, arrays: dict):
        for name in (*PANEL_FIELDS, "day_volume", "hour", "weekday"):
            setattr(self, name, arrays[name])
        self.btc, self.eth = int(arrays["btc"]), int(arrays["eth"])
        self.shape = self.close.shape


class Settings:
    """PARAMS as a strategy sees it: values by name, and no way to list the names."""

    def __init__(self, values: dict):
        self._values = values

    def __getitem__(self, name: str) -> float:
        return self._values[name]


def check_code(code: str) -> ast.Module:
    """Raise UnsafeCode unless every construct in the file is on the allow-list."""
    tree = ast.parse(code)
    # Settings read past p, or set a second time, would escape the "nearby settings" attack.
    the_params = next((id(n.targets[0]) for n in tree.body if _sets_params(n)), None)
    for node in ast.walk(tree):
        where = f"line {getattr(node, 'lineno', '?')}"
        if not isinstance(node, ALLOWED_NODES):
            raise UnsafeCode(f"{where}: {type(node).__name__} is not allowed")
        if isinstance(node, ast.Attribute) and node.attr not in ALLOWED_ATTRIBUTES:
            raise UnsafeCode(f"{where}: attribute .{node.attr} is not allowed")
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            raise UnsafeCode(f"{where}: attributes cannot be assigned")
        if isinstance(node, ast.Name) and node.id.startswith("_") and node.id != "_":
            raise UnsafeCode(f"{where}: name {node.id} is not allowed")
        if isinstance(node, ast.Name) and node.id == "PARAMS" and id(node) != the_params:
            raise UnsafeCode(f'{where}: PARAMS is written once and only read as p["name"]')
    for node in tree.body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not (docstring or isinstance(node, (ast.FunctionDef, ast.Assign))):
            raise UnsafeCode(f"line {node.lineno}: only constants and functions are allowed at the top level")
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if "weights" not in names:
        raise UnsafeCode("the file must define weights(panel, p)")
    read_params(code)
    for node in tree.body:
        if not _sets_params(node):
            _require_plain_numbers(node)
            _require_plain_strings(node)
    return tree


def _sets_params(node: ast.AST) -> bool:
    return (isinstance(node, ast.Assign) and len(node.targets) == 1
            and getattr(node.targets[0], "id", "") == "PARAMS")


def _require_plain_numbers(tree: ast.AST) -> None:
    """No hidden choices, neither written out nor put together from other numbers."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Constant, ast.BinOp)):
            continue
        parts = list(ast.walk(node))
        if not all(isinstance(n, ARITHMETIC) for n in parts):
            continue
        simple = all(type(n.value) in (int, float) for n in parts if isinstance(n, ast.Constant))
        if isinstance(node, ast.BinOp) and (not simple or any(isinstance(n, SLOW) for n in parts)):
            raise UnsafeCode(f"line {node.lineno}: this calculation with constants is not allowed")
        if not simple:
            continue  # text and True, False or None
        try:
            value = eval(compile(ast.Expression(node), "constant", "eval"), {"__builtins__": {}})
        except ArithmeticError:
            value = math.nan
        if abs(value) not in PLAIN_NUMBERS and not abs(value) <= SMALLEST_CHOICE:
            raise UnsafeCode(f"line {node.lineno}: the number {value} must be a named entry in PARAMS")


def _require_plain_strings(tree: ast.AST) -> None:
    """Text may only stand in p["name"], in an option such as kind="stable", in a comment or in an error.

    Anywhere else it could be turned into a number that is not in PARAMS.
    """
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            allowed |= {id(n) for n in ast.walk(node)}
        elif isinstance(node, ast.Subscript):
            allowed.add(id(node.slice))
        elif isinstance(node, ast.Expr):
            allowed.add(id(node.value))
        elif isinstance(node, ast.keyword):
            if getattr(node.value, "value", None) in OPTIONS:
                allowed.add(id(node.value))
        elif isinstance(node, ast.arguments) and node.kwarg:
            raise UnsafeCode("** arguments are not allowed")
    for node in ast.walk(tree):
        value = node.value if isinstance(node, ast.Constant) else None
        if isinstance(value, (bytes, complex)) or (isinstance(value, str) and id(node) not in allowed):
            raise UnsafeCode(f"line {node.lineno}: text is not allowed here")


def read_params(code: str) -> dict[str, float]:
    """The PARAMS dict, read without running the code."""
    for node in ast.parse(code).body:
        if _sets_params(node):
            try:
                params = ast.literal_eval(node.value)
            except (ValueError, TypeError) as e:
                raise UnsafeCode("PARAMS must be a plain dict") from e
            if not isinstance(params, dict):
                raise UnsafeCode("PARAMS must be a plain dict")
            if all(isinstance(k, str) and k.isidentifier() and type(v) in (int, float)
                   for k, v in params.items()):
                return params
            raise UnsafeCode("PARAMS may only contain names and numbers")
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
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_BYTES, FILE_BYTES))
    if sys.platform == "linux":  # macOS does not support an address-space limit
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
        Path("/proc/self/oom_score_adj").write_text("1000")  # if memory runs out, this process goes first


def column_order(code: str, coins: tuple[str, ...]) -> np.ndarray:
    """Hide which column is which coin. The order depends on the code, so no file can rely on it."""
    salt = hashlib.sha256(code.encode()).hexdigest()
    return np.argsort([hashlib.sha256(f"{salt}{coin}".encode()).hexdigest() for coin in coins])


def run_strategy(code: str, params: dict, panel: Panel, seconds: float = WALL_SECONDS) -> np.ndarray:
    """Check the code, run it in a separate process, return its target weights."""
    n = len(panel.t)
    return run_ranges(code, params, panel, [(0, n)], n, seconds)[0]


def run_ranges(
    code: str, params: dict, panel: Panel, ranges: list[tuple[int, int]], tail: int,
    seconds: float = WALL_SECONDS,
) -> list[np.ndarray]:
    """Run the strategy on several slices of history; return the last `tail` rows of each result."""
    check_code(code)
    order = column_order(code, panel.coins)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name).resolve()
        np.savez(folder / "in.npz", **view_arrays(panel.columns(order)))
        (folder / "strategy.py").write_text(code)
        (folder / "job.txt").write_text(repr({"params": params, "ranges": ranges, "tail": tail}))
        prefix = confine.macos_prefix(folder) if sys.platform == "darwin" else []
        with open(folder / "errors.txt", "wb") as errors:
            try:
                done = subprocess.run(
                    [*prefix, sys.executable, "-I", "-m", "gauntlet.engine.sandbox", str(folder)],
                    env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
                    cwd=folder, stdout=subprocess.DEVNULL, stderr=errors,
                    timeout=seconds, preexec_fn=_limit_resources,
                )
            except subprocess.TimeoutExpired as e:
                raise StrategyError("timed out") from e
        if done.returncode != 0:
            raise StrategyError(_last_line(folder / "errors.txt") or f"exit code {done.returncode}")
        results = []
        for k, (start, stop) in enumerate(ranges):
            file = folder / f"out{k}.npy"
            if file.stat().st_size > min(tail, stop - start) * len(panel.coins) * 8 + 1000:
                raise StrategyError("the result is larger than the panel")
            results.append(np.load(file))
    out = []
    for weights, (start, stop) in zip(results, ranges, strict=True):
        expected = (min(tail, stop - start), len(panel.coins))
        if weights.shape != expected:
            raise StrategyError(f"weights have shape {weights.shape}, expected {expected}")
        restored = np.empty_like(weights)
        restored[:, order] = weights
        out.append(restored)
    return out


def _last_line(path: Path) -> str:
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - 2000))
        lines = f.read().decode(errors="replace").strip().splitlines()
    return lines[-1][:500] if lines else ""


def _child(folder: Path) -> None:
    code = (folder / "strategy.py").read_text()
    job = ast.literal_eval((folder / "job.txt").read_text())
    arrays = dict(np.load(folder / "in.npz"))
    for a in arrays.values():
        a.setflags(write=False)
    program = compile(check_code(code), "strategy.py", "exec")
    if sys.platform == "linux":
        confine.lock_linux(folder)
    for k, (start, stop) in enumerate(job["ranges"]):
        # A fresh scope each time, so nothing remembered from one slice can reach the next.
        scope = {"__builtins__": {**SAFE_BUILTINS, "__import__": _import_for_numpy}, "np": np, "math": math}
        exec(program, scope)
        view = View({name: a[start:stop] if a.ndim else a for name, a in arrays.items()})
        expected = view.shape
        result = np.asarray(scope["weights"](view, Settings(job["params"])), dtype=np.float64)
        if result.shape != expected:
            raise ValueError(f"weights have shape {result.shape}, expected {expected}")
        np.save(folder / f"out{k}.npy", result[-job["tail"] :])


if __name__ == "__main__":
    _child(Path(sys.argv[1]))
