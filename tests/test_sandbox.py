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


@pytest.mark.parametrize("line", ["x = open(1)", "x = getattr(panel, p)", "x = eval(1)", "x = dict(n372=0)"])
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


def noisy_panel(bars=80, coins=3):
    rng = np.random.default_rng(0)
    return make_panel(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (bars, coins)), axis=0)))


@pytest.mark.parametrize("when", ["np.arange(len(panel.hour)) < 100",
                                  "(panel.weekday == 0) & (panel.hour == 0)"])
def test_rare_or_early_peeking_is_caught(when):
    code = f"""
PARAMS = {{"size": 0.1}}
def weights(panel, p):
    ahead = np.vstack([panel.close[1:], panel.close[-1:]]) / panel.close - 1
    use = {when}
    return p["size"] * np.sign(ahead) * use[:, None]
"""
    panel = noisy_panel(bars=700)
    with pytest.raises(causality.LooksAhead):
        causality.check(code, {"size": 0.1}, panel, run_strategy(code, {"size": 0.1}, panel))


def test_columns_are_shuffled_but_results_come_back_in_place():
    code = body("return np.where(np.arange(panel.shape[1]) == panel.btc, 0.5, 0.0) + 0 * panel.close")
    panel = noisy_panel(coins=12)
    w = run_strategy(code, {"a": 1}, panel)
    assert (w[:, 0] == 0.5).all() and (w[:, 1:] == 0).all()
    first = body("return np.where(np.arange(panel.shape[1]) == 0, 0.5, 0.0) + 0 * panel.close")
    picked = {int(run_strategy(first + f"# {k}\n", {"a": 1}, panel)[0].argmax()) for k in range(4)}
    assert picked != {0}


def test_numbers_that_are_choices_must_be_parameters():
    check_code(body("return 0.5 * panel.close / (panel.volume + 1e-9)"))
    with pytest.raises(UnsafeCode, match="0.07"):
        check_code(body("return np.where(panel.premium > 0.07, 1, 0)"))


def test_memory_does_not_carry_over_between_slices():
    code = 'PARAMS = {"a": 1}\nSEEN = []\ndef weights(panel, p):\n    SEEN.append(1)\n' \
           "    return np.full(panel.shape, float(len(SEEN)))\n"
    panel = noisy_panel(bars=700)
    causality.check(code, {"a": 1}, panel, run_strategy(code, {"a": 1}, panel))


@pytest.mark.parametrize("line", ["np.random = 1", "panel.shape = (1, 1)", "del np.abs", "p.x = 1"])
def test_nothing_can_be_left_behind_on_shared_objects(line):
    with pytest.raises(UnsafeCode):
        check_code(f'PARAMS = {{"a": 1}}\ndef weights(panel, p):\n    {line}\n    return panel.close\n')


def test_an_oversized_answer_is_refused():
    code = 'PARAMS = {"n": 5000}\ndef weights(panel, p):\n    return np.zeros((len(panel.close), p["n"]))\n'
    with pytest.raises(StrategyError, match="shape"):
        run_strategy(code, {"n": 5000}, make_panel(np.ones((50, 3))))


def test_a_huge_error_message_is_cut():
    code = 'PARAMS = {"n": 1e7}\ndef weights(panel, p):\n    raise ValueError("x" * int(p["n"]))\n'
    with pytest.raises(StrategyError) as error:
        run_strategy(code, {"n": 1e7}, make_panel(np.ones((50, 3))))
    assert len(str(error.value)) <= 500



@pytest.mark.parametrize("line", [
    "x = 0.004", "x = 2 / 500", "x = -(6 * 24 + 1)", "x = 2 ** 0.5", "x = 1 << 5", "x = len('a' * 24)",
    "x = '0.004'", "x = b'ab'", "x = 3j", "x = 'a_long_piece_of_text_as_a_number'", "x = True + 6 * 4",
    "x = int('hc', 24)", "x = len('abcdefg')", "x = (lambda **k: k)(n372=0)",
    "x = 'abc'", "x = 'abc'[1]", "x = sum(1 for _ in 'abcdef')",
])
def test_a_choice_cannot_hide_outside_the_settings(line):
    with pytest.raises(UnsafeCode):
        check_code(body(line))


@pytest.mark.parametrize("line", [
    "x = p['a'] * 2", "x = -1",
    "x = panel.close * 1e-9", "x = 24 / 4", "x = np.sort(panel.close, kind='stable')",
    "x = panel.btc is None", "'a comment about 0.004'",
])
def test_plain_numbers_and_options_are_allowed(line):
    check_code(body(line))


def test_code_that_never_ends_is_stopped():
    with pytest.raises(StrategyError):
        run_strategy(body("while True: pass"), {"a": 1}, make_panel([1.0, 2.0]), seconds=1)


def test_the_names_of_settings_cannot_carry_numbers():
    with pytest.raises(UnsafeCode, match="names and numbers"):
        check_code(GOOD.replace('"size": 0.1', '"0.0372": 1.0, "size": 0.1'))
    with pytest.raises(StrategyError):
        run_strategy(body("x = [k for k in p]"), {"a": 1}, make_panel([1.0, 2.0]))


@pytest.mark.parametrize("call", ["sum(axis=1)", "mean(axis=1)", "std(axis=1)", "any(axis=1)", "all()",
                                  "min(axis=1)", "max()", "prod()", "clip(0, 1)", "round(2)", "argsort()"])
def test_array_methods_work_on_their_first_use(call):
    run_strategy(body(f"x = panel.close.{call}"), {"a": 1}, make_panel(np.ones((5, 3))))


@pytest.mark.parametrize("code", [
    GOOD.replace('p["size"]', 'PARAMS["size"]'),
    GOOD + "\nPARAMS = {'size': 0.2}\n",
    GOOD.replace("PARAMS =", "PARAMS = OTHER ="),
    GOOD.replace('p["size"]', "np.float64('0.0037')"),
    GOOD.replace('p["size"]', "(lambda s: float(s))(s='0.0037')"),
    GOOD.replace('p["size"]', "np.asarray(a='0.0037', dtype=float)"),
])
def test_settings_cannot_hide_from_the_nearby_settings_attack(code):
    assert code != GOOD
    with pytest.raises(UnsafeCode):
        check_code(code)


def test_an_unused_loop_variable_is_fine():
    check_code(body("for _ in range(2):\n        pass"))
