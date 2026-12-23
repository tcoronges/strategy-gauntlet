"""Prove that a strategy does not look into the future.

The strategy is re-run on history that stops at several random moments. If any earlier decision
changes, the strategy was using data from after that decision. The same re-runs start late, which
checks that live trading (which only loads recent history) makes the same decisions.
"""

import numpy as np

from gauntlet.config import settings
from gauntlet.data.panel import Panel
from gauntlet.engine.sandbox import run_strategy

CUTS = 8
TOLERANCE = 1e-9


class LooksAhead(RuntimeError):
    pass


class DependsOnStart(RuntimeError):
    pass


def check(code: str, params: dict, panel: Panel, weights: np.ndarray, seed: int = 11) -> None:
    rng = np.random.default_rng(seed)
    lookback = settings()["engine"]["lookback_bars"]
    n = len(weights)
    active = np.flatnonzero(np.abs(np.diff(np.nan_to_num(weights), axis=0)).sum(axis=1)) + 1
    candidates = active[active > lookback]
    if len(candidates) < CUTS:
        candidates = np.arange(min(lookback, n // 2), n)
    for cut in sorted(rng.choice(candidates, size=min(CUTS, len(candidates)), replace=False)):
        stop = int(cut) + 1
        again = run_strategy(code, params, panel.rows(0, stop))
        if not np.allclose(np.nan_to_num(again), np.nan_to_num(weights[:stop]), atol=TOLERANCE):
            raise LooksAhead(f"decisions before bar {stop} change when later data is removed")
        if stop > lookback:
            recent = run_strategy(code, params, panel.rows(stop - lookback, stop))
            if not np.allclose(np.nan_to_num(recent[-1]), np.nan_to_num(weights[stop - 1]), atol=1e-6):
                raise DependsOnStart(f"the decision at bar {stop} needs more than {lookback} bars of history")
