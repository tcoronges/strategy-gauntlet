"""Prove that a strategy does not look into the future.

The strategy is re-run on history that stops at many different moments. If an earlier decision
changes, the strategy was using data from after that decision. One moment is drawn for every
combination of hour and weekday, so a peek that happens only at certain times is found too. The same
re-runs start late, which checks that live trading (which only loads recent history) decides the same.
"""

import hashlib

import numpy as np

from gauntlet.config import settings
from gauntlet.data.panel import Panel
from gauntlet.engine.sandbox import run_ranges, view_arrays

ROUNDS = 2              # cuts per combination of hour and weekday
PER_PROCESS = 12
TAIL = 60               # decisions compared before each cut
TOLERANCE = 1e-9
START_TOLERANCE = 1e-6


class LooksAhead(RuntimeError):
    pass


class DependsOnStart(RuntimeError):
    pass


def cut_points(weights: np.ndarray, panel: Panel, seed: int) -> list[int]:
    """Bars to stop after: the last bars before a changed decision come first in every time slot."""
    rng = np.random.default_rng(seed)
    clock = view_arrays(panel)
    slot = clock["weekday"] * 24 + clock["hour"]
    changes = np.abs(np.diff(np.nan_to_num(weights), axis=0, prepend=0)).sum(axis=1) > 0
    chosen: set[int] = set()
    for value in np.unique(slot):
        inside = slot[:-1] == value
        for wanted in (inside & changes[:-1], inside):
            candidates = np.flatnonzero(wanted)
            if len(candidates):
                chosen |= set(rng.choice(candidates, min(ROUNDS, len(candidates)), replace=False).tolist())
    return sorted(chosen)


def _differs(a: np.ndarray, b: np.ndarray, tolerance: float) -> bool:
    return not np.allclose(np.nan_to_num(a), np.nan_to_num(b), rtol=0, atol=tolerance)


def check(code: str, params: dict, panel: Panel, weights: np.ndarray) -> None:
    lookback = settings()["engine"]["lookback_bars"]
    seed = int(hashlib.sha256(code.encode()).hexdigest()[:8], 16)
    stops = [cut + 1 for cut in cut_points(weights, panel, seed)]
    for k in range(0, len(stops), PER_PROCESS):
        some = stops[k : k + PER_PROCESS]
        shorter = run_ranges(code, params, panel, [(0, s) for s in some], TAIL)
        for stop, again in zip(some, shorter, strict=True):
            if _differs(again, weights[max(0, stop - TAIL) : stop], TOLERANCE):
                raise LooksAhead(f"decisions before bar {stop} change when later data is removed")
        late = [s for s in some if s > lookback]
        if not late:
            continue
        recent = run_ranges(code, params, panel, [(s - lookback, s) for s in late], 1)
        for stop, again in zip(late, recent, strict=True):
            if _differs(again[-1], weights[stop - 1], START_TOLERANCE):
                raise DependsOnStart(f"the decision at bar {stop} needs more than {lookback} bars of history")
