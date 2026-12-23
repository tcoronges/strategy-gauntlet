import numpy as np
import pytest
from helpers import make_panel

from gauntlet.engine import causality
from gauntlet.engine.sandbox import StrategyError, UnsafeCode, check_code, read_params, run_strategy
from gauntlet.engine.selfcheck import PEEKING

GOOD = """
PARAMS = {"size": 0.1}
def weights(panel, p):
    return np.where(panel.alive, p["size"], 0.0)
"""


def body(line):
    return f'PARAMS = {{"a": 1}}\ndef weights(panel, p):\n    {line}\n    return panel.close\n'


@pytest.mark.parametrize("line", [
    "import os", "x = open('f')" ".read()", "x = np.load('f')", "x = panel.__class__", "x = np.lib",
    "x = panel.close.tofile('f')", "x = ().__class__", "x = __builtins__", "x = panel.close.dump('f')",
    "x = '{0.__class__}'.format(1)", "x = np.ctypeslib", "x = panel.close.base", "x = panel.close.ctypes",
])
def test_dangerous_code_is_refused(line):
    with pytest.raises(UnsafeCode):
        check_code(body(line))


@pytest.mark.parametrize("line", ["x = open('f')", "x = getattr(panel, 'close')", "x = eval('1')"])
def test_missing_builtins_fail_at_run_time(line):
    with pytest.raises(StrategyError):
        run_strategy(body(line), {"a": 1}, make_panel([1.0, 2.0]))


def test_runs_and_returns_weights():
    w = run_strategy(GOOD, read_params(GOOD), make_panel(np.full((5, 3), 100.0)))
    assert w.shape == (5, 3) and (w == 0.1).all()


def test_strategy_cannot_change_its_inputs():
    with pytest.raises(StrategyError):
        run_strategy(body("panel.close[0] = 1"), {"a": 1}, make_panel([1.0, 2.0]))


def test_wrong_shape_is_an_error():
    with pytest.raises(StrategyError):
        run_strategy(body("return panel.close[1:]"), {"a": 1}, make_panel([1.0, 2.0]))


def test_peeking_at_the_future_is_caught():
    rng = np.random.default_rng(0)
    panel = make_panel(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (80, 3)), axis=0)))
    w = run_strategy(PEEKING, {"size": 0.1}, panel)
    with pytest.raises(causality.LooksAhead):
        causality.check(PEEKING, {"size": 0.1}, panel, w)


def test_honest_strategy_passes_the_same_check():
    panel = make_panel(np.full((80, 3), 100.0))
    causality.check(GOOD, {"size": 0.1}, panel, run_strategy(GOOD, {"size": 0.1}, panel))
