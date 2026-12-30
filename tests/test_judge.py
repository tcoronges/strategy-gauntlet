"""The whole judging path on made-up markets where the truth is known."""

import dataclasses
import threading

import numpy as np
import pytest

from gauntlet.config import MARKET_DB
from gauntlet.engine import costs, segments
from gauntlet.engine.evaluate import evaluate, make_weights
from gauntlet.engine.selfcheck import FOLLOW_PREMIUM, synthetic_panel
from gauntlet.research import attacks, judge, ledger, thresholds
from gauntlet.research.strategies import Strategy

CODE = FOLLOW_PREMIUM.replace('"size": 0.1', '"size": 0.1, "sign": 1.0').replace(
    'p["size"] * signal', 'p["size"] * p["sign"] * signal')


@pytest.fixture(autouse=True)
def market(monkeypatch):
    """Two periods with the same real edge: extreme premiums snap back."""
    def flat_benchmark(paths, ends):
        return 100 * 1.0001 ** np.arange(len(ends))

    def segment(name, seed, bars):
        return segments.Segment(name, synthetic_panel(0.01, bars=bars, seed=seed), 6, [MARKET_DB])

    monkeypatch.setattr(segments.panels, "benchmark_series", flat_benchmark)
    monkeypatch.setattr(segments, "development", lambda: [segment("development", 5, 1500)])
    monkeypatch.setattr(segments, "locked", lambda: segment("locked", 6, 900))
    monkeypatch.setattr(judge.vault, "fingerprint", lambda: "sealed")
    ledger.append("earlier_work", attempts=3, ideas=[])
    ledger.append("vault_sealed", fingerprint="sealed")
    ledger.append("engine_check", engine=thresholds.engine_hash(), passed=True)


def strategy(name="s", code=CODE):
    return Strategy(name, code, "rules")


def test_a_real_edge_goes_all_the_way_once_and_only_once():
    s = strategy()
    assert judge.test_development(s), judge.labels()["s"]["reason"]
    with pytest.raises(judge.Refused, match="critic"):
        judge.look_at_locked(s)
    judge.record_critic(s, False, "weak")
    assert judge.look_at_locked(s), judge.labels()["s"]["reason"]
    assert judge.labels()["s"]["label"] == judge.PASSED_HISTORY
    with pytest.raises(judge.Refused, match="one look"):
        judge.look_at_locked(s)
    assert ledger.attempts() == 4 and ledger.locked_looks() == 1


def test_renaming_or_commenting_does_not_buy_a_second_try():
    s = strategy()
    judge.test_development(s)
    judge.record_critic(s, True, "fake")
    for again in (strategy(code=CODE + "# new\n"), strategy("other"), strategy("other", '"""Doc."""' + CODE)):
        with pytest.raises(judge.Refused, match="already tested as s"):
            judge.test_development(again)
        with pytest.raises(judge.Refused):
            judge.look_at_locked(again)


def test_a_near_copy_of_an_idea_that_had_its_turn_is_rejected():
    judge.test_development(strategy())
    judge.record_critic(strategy(), True, "fake")
    assert not judge.test_development(strategy("copy", CODE.replace('"entry": 0.004', '"entry": 0.0041')))
    assert "similarity" in judge.labels()["copy"]["reason"]


def test_a_crash_in_the_test_is_a_rejection(monkeypatch):
    monkeypatch.setattr(attacks, "run", lambda *a: 1 / 0)
    assert not judge.test_development(strategy())
    assert "ZeroDivisionError" in judge.labels()["s"]["reason"]


def test_nothing_is_judged_by_an_unproven_engine_or_an_uncounted_past(monkeypatch):
    monkeypatch.setattr(ledger, "of_kind", lambda kind, entries=None: [])
    with pytest.raises(judge.Refused, match="unproven"):
        judge.test_development(strategy())
    monkeypatch.setattr(judge, "engine_is_proven", lambda: True)
    with pytest.raises(judge.Refused, match="before this project"):
        judge.test_development(strategy())


def test_changing_a_cost_or_a_locked_date_changes_the_engine_version(monkeypatch):
    before = thresholds.engine_hash()
    thresholds.engine_hash.cache_clear()
    changed = {k: dict(v) for k, v in thresholds.settings().items()}
    changed["costs"]["taker_fee_bps"] = 0.0
    monkeypatch.setattr(thresholds, "settings", lambda: changed)
    assert thresholds.engine_hash() != before
    thresholds.engine_hash.cache_clear()


def test_settings_that_change_nothing_do_not_count_as_nearby_settings():
    history, cost = segments.development(), costs.load()
    padded = CODE.replace('"size"', '"unused": 5, "also_unused": 7, "size"', 1)
    params = {"unused": 5, "also_unused": 7, "size": 0.1, "sign": 1.0, "entry": 0.004}
    weights = make_weights(padded, params, history)
    moved = attacks.try_neighbours(padded, params, weights, history, cost, 0.25)
    assert {m["setting"] for m in moved} == {"size", "sign"}
    fragile = ('PARAMS = {"k": 39}\ndef weights(panel, p):\n'
               '    return 0 * panel.close * panel.alive[0, p["k"]]\n')
    weights = make_weights(fragile, {"k": 39}, history)
    broken = attacks.try_neighbours(fragile, {"k": 39}, weights, history, cost, 0.25)
    assert broken == [{"setting": "k", "value": 49, "return": -1.0}]
    assert attacks.knife_edges([{"setting": "a", "return": -0.1}, {"setting": "a", "return": 0.2},
                                {"setting": "b", "return": -0.1}, {"setting": "b", "return": -0.2}]) == 1


HEDGED = """
PARAMS = {"size": 0.1}
def weights(panel, p):
    out = np.where(panel.alive, p["size"], 0.0)
    out[:, panel.btc] = 0
    out[:, panel.btc] = -np.sum(out, axis=1)
    return out
"""


def test_the_hedge_is_not_the_best_coin_and_shrinks_with_the_coin_it_hedged():
    """BTC falls and one coin does not: the short hedge earns most, but that is not where the edge is."""
    bars = 600
    fall = 100 * np.exp(-np.arange(bars) * 0.0005)
    close = np.column_stack([fall, fall, fall, np.full(bars, 100.0)])
    small = synthetic_panel(0.0, bars=bars, coins=4)
    panel = dataclasses.replace(small, open=np.vstack([close[:1], close[:-1]]), high=close * 1.0001,
                                low=close * 0.9999, close=close)
    history, cost = [segments.Segment("x", panel, 6, [MARKET_DB])], costs.load()
    weights = make_weights(HEDGED, {"size": 0.1}, history)
    base = evaluate(weights, history, cost)
    assert next(iter(base.pnl_by_coin())) == "BTC"
    assert attacks.best_coin(base, weights, history) == "C3"
    assert base.metrics.total_return > 0.01
    without = attacks.without_coin(HEDGED, {"size": 0.1}, history, cost, "C3")
    assert without.coins == 3 and without.metrics.total_return < 0


def test_a_btc_eth_pair_is_an_edge_and_not_a_hedge():
    panel = dataclasses.replace(synthetic_panel(0.0, bars=50, coins=4), coins=("BTC", "ETH", "C2", "C3"))
    history = [segments.Segment("x", panel, 6, [MARKET_DB])]
    pair, hedged = np.zeros((50, 4)), np.zeros((50, 4))
    pair[:, :2] = 0.1, -0.1
    hedged[:, :] = -0.2, 0.0, 0.1, 0.1
    assert not attacks.is_hedge("BTC", [pair], history) and not attacks.is_hedge("ETH", [pair], history)
    assert attacks.is_hedge("BTC", [hedged], history) and not attacks.is_hedge("C2", [hedged], history)
    assert not attacks.is_hedge("BTC", [np.where(hedged < 0, 3 * hedged, hedged)], history)


def test_the_removed_coin_can_still_be_watched():
    full = segments.development()[0]
    smaller = full.without("C3")
    column = full.panel.coins.index("C3")
    assert not smaller.panel.alive[:, column].any()
    assert np.array_equal(smaller.panel.close, full.panel.close, equal_nan=True)


def started(name="s", **changed):
    s = strategy(name)
    ledger.append("trial", **judge._identity(s))
    for kind in ("development_result", "attack_result"):
        ledger.append(kind, **{**judge._identity(s), **judge._stamp(), **changed}, passed=True)


def test_an_idea_from_before_a_rule_change_is_closed():
    started()
    judge.close_interrupted()
    assert judge.labels()["s"]["label"] == judge.IN_REVIEW
    started("old", rules="other")
    judge.close_interrupted()
    assert "changed" in judge.labels()["old"]["reason"]


def test_a_test_that_is_still_running_is_not_closed():
    ledger.append("trial", **judge._identity(strategy()))
    with judge._one_at_a_time():
        closing = threading.Thread(target=judge.close_interrupted)
        closing.start()
        closing.join(0.3)
        assert closing.is_alive() and judge.labels()["s"]["label"] == judge.IN_REVIEW
    closing.join(10)
    assert "in the middle" in judge.labels()["s"]["reason"]


BTC_ONLY = """
PARAMS = {"size": 0.4, "entry": 0.004}
def weights(panel, p):
    premium = np.nan_to_num(panel.premium)
    signal = np.where(premium > p["entry"], -1.0, np.where(premium < -p["entry"], 1.0, 0.0))
    out = np.where(panel.alive, p["size"] / 24 * signal, 0.0)
    out[:, panel.btc] = p["size"] * signal[:, panel.btc]
    dead = ~panel.alive
    return out - dead * (out[:, panel.btc] / np.maximum(dead.sum(axis=1), 1))[:, None]
"""


def test_weights_on_coins_that_cannot_be_traded_do_not_make_a_hedge():
    whole = synthetic_panel(0.0, bars=60, coins=10)
    alive = whole.alive.copy()
    alive[:, 5:] = False
    history = [segments.Segment("x", dataclasses.replace(whole, alive=alive), 6, [MARKET_DB])]
    weights = make_weights(BTC_ONLY, {"size": 0.4, "entry": 0.004}, history)
    assert not attacks.is_hedge("BTC", weights, history)


def test_a_change_of_size_is_no_proof_of_robustness():
    history, cost = segments.development(), costs.load()
    code = FOLLOW_PREMIUM.replace('"size": 0.1', '"size": 0.1, "coins": 20').replace(
        "np.where(panel.alive,", 'np.where(panel.alive & (np.arange(panel.shape[1]) < p["coins"]),')
    for size in (0.1, 6.0):  # 6.0 is cut to the hard limit, so moving it changes nothing at all
        params = {"size": size, "coins": 20, "entry": 0.004}
        weights = make_weights(code, params, history)
        moved = attacks.try_neighbours(code, params, weights, history, cost, 0.25)
        assert [m["setting"] for m in moved] == ["coins", "coins"]
    params = {"size": 0.1, "entry": 0.004}  # nothing but size matters here, so size has to do
    weights = make_weights(FOLLOW_PREMIUM, params, history)
    moved = attacks.try_neighbours(FOLLOW_PREMIUM, params, weights, history, cost, 0.25)
    assert [m["setting"] for m in moved] == ["size", "size"]


def test_a_whole_number_size_is_still_a_size():
    history, cost = segments.development(), costs.load()
    code = ('PARAMS = {"size": 1, "coins": 20}\ndef weights(panel, p):\n'
            '    chosen = panel.alive & (np.arange(panel.shape[1]) < p["coins"])\n'
            '    return np.where(chosen, p["size"] / 100, 0.0)\n')
    params = {"size": 1, "coins": 20}  # size moves to 0 and to 2
    moved = attacks.try_neighbours(code, params, make_weights(code, params, history), history, cost, 0.25)
    assert [m["setting"] for m in moved] == ["coins", "coins"]


def test_never_trading_or_reversing_is_not_a_change_of_size():
    base = np.array([0.1, 0.0, -0.2])
    assert attacks.only_resizes(base * 1.25, base)
    assert not attacks.only_resizes(base * 0, base) and not attacks.only_resizes(-base, base)
