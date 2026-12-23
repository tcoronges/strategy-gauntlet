"""Decide a strategy's fate. The only module that opens the locked slice.

Order of play:
  1. development test (logged as an attempt, which raises the bar for everyone after it)
  2. attacks on that result
  3. a critic argues that the result is fake (recorded with `record_critic`)
  4. one logged look at the locked slice

Labels: rejected, passed history, paper trading, ready for a small real-money test.
"""

import fcntl
from contextlib import contextmanager

import numpy as np

from gauntlet import config
from gauntlet.config import settings
from gauntlet.data import vault
from gauntlet.engine import costs as cost_models
from gauntlet.engine import segments
from gauntlet.engine.evaluate import evaluate, make_weights
from gauntlet.research import attacks, gates, ledger, thresholds
from gauntlet.research.strategies import Strategy, trial_id

REJECTED = "rejected"
PASSED_HISTORY = "passed history"
PAPER = "paper trading"
READY = "ready for a small real-money test"
IN_REVIEW = "in review"


class Refused(RuntimeError):
    pass


@contextmanager
def _one_at_a_time():
    """Hold a lock, so that two judges can never both take the same look at the locked slice."""
    path = config.LEDGER.with_name("judge.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _stamp() -> dict:
    return {"rules": thresholds.rules_hash(), "engine": thresholds.engine_hash()}


def _identity(strategy: Strategy) -> dict:
    return {"strategy": strategy.name, "trial": trial_id(strategy), "code": strategy.fingerprint}


def _verdict(strategy: Strategy, label: str, reason: str) -> None:
    ledger.append("verdict", **_identity(strategy), **_stamp(), label=label, reason=reason)


def engine_is_proven() -> bool:
    done = [e for e in ledger.of_kind("engine_check") if e["engine"] == thresholds.engine_hash()]
    return bool(done) and done[-1]["passed"]


def require_ready() -> None:
    """Refuse to judge with an unproven engine, or while earlier attempts are not being counted."""
    if not engine_is_proven():
        raise Refused("run `python -m gauntlet.engine.selfcheck` first: this engine version is unproven")
    if not ledger.of_kind("earlier_work"):
        raise Refused("the attempts made before this project are not in the log yet")


def require_testable() -> None:
    """Refuse to look for ideas when none could be tested, whatever the idea."""
    require_ready()
    segments.development()


def already_tested(strategy: Strategy, entries: list[dict]) -> str | None:
    """The name under which the same code was tested before, whatever it is called now."""
    return next((e["strategy"] for e in ledger.of_kind("trial", entries)
                 if e["code"] == strategy.fingerprint or e["trial"] == trial_id(strategy)), None)


def similarity(returns: np.ndarray, entries: list[dict]) -> float:
    """Highest correlation with an earlier idea that already met the critic or the locked slice."""
    had_a_turn = {e["trial"] for e in entries if e["kind"] in ("critic", "locked_look_opened")}
    earlier = [np.array(e["returns"]) for e in ledger.of_kind("development_result", entries)
               if e["trial"] in had_a_turn and len(e["returns"]) == len(returns)]
    if returns.std() < 1e-12:
        return 0.0
    return max((float(np.corrcoef(returns, e)[0, 1]) for e in earlier if e.std() > 1e-12), default=0.0)


def _failed_names(checks: list[gates.Check]) -> str:
    return "; ".join(f"{c.name}: {c.value:.4g} (limit {c.limit:.4g})" for c in checks if not c.passed)


def test_development(strategy: Strategy) -> bool:
    """Development test and attacks. Returns whether the strategy is still alive."""
    with _one_at_a_time():
        require_ready()
        if earlier := already_tested(strategy, ledger.read()):
            raise Refused(f"these rules were already tested as {earlier}; read the log instead")
        history = segments.development()
        # The attempt is logged before it runs, so a crash or an unwanted result still counts.
        ledger.append("trial", **_identity(strategy), **_stamp(), params=strategy.params)
        try:
            return _develop(strategy, history)
        except Exception as e:  # whatever goes wrong with untrusted code, it does not pass
            _verdict(strategy, REJECTED, f"the test could not finish: {type(e).__name__}: {e}")
            return False


def _develop(strategy: Strategy, history: list[segments.Segment]) -> bool:
    identity, costs, entries = _identity(strategy), cost_models.load(), ledger.read()
    attempts = ledger.attempts(entries)
    weights = make_weights(strategy.code, strategy.params, history, check=True)
    base = evaluate(weights, history, costs)
    checks = gates.development(base, attempts, similarity(base.returns, entries))
    ledger.append(
        "development_result", **identity, **_stamp(), attempts=attempts, passed=gates.passed(checks),
        checks=[c.as_dict() for c in checks], summary=base.summary(),
        returns=[round(float(r), 6) for r in base.returns],
    )
    attack_checks, details = attacks.run(
        strategy.code, strategy.params, weights, history, costs, base, settings()["engine"]["bankroll_usd"]
    )
    ledger.append(
        "attack_result", **identity, **_stamp(), passed=gates.passed(attack_checks),
        checks=[c.as_dict() for c in attack_checks], **details,
    )
    failures = _failed_names(checks + attack_checks)
    if failures:
        _verdict(strategy, REJECTED, f"development history: {failures}")
    return not failures


def record_critic(strategy: Strategy, fatal: bool, argument: str) -> bool:
    """Store the case against the strategy. A fatal flaw rejects it; nothing here can approve it."""
    ledger.append("critic", **_identity(strategy), fatal=fatal, argument=argument)
    if fatal:
        _verdict(strategy, REJECTED, f"critic: {argument[:500]}")
    return not fatal


def look_at_locked(strategy: Strategy) -> bool:
    """The single look at the locked slice."""
    with _one_at_a_time():
        return _look(strategy)


def _look(strategy: Strategy) -> bool:
    require_ready()
    entries, identity = ledger.read(), _identity(strategy)
    mine = [e for e in entries if e.get("trial") == identity["trial"]]
    if any(e["strategy"] == strategy.name or e["code"] == strategy.fingerprint
           for e in ledger.of_kind("locked_look_opened", entries)):
        raise Refused(f"{strategy.name} has already used its one look")
    if any(e["kind"] == "verdict" and e["label"] == REJECTED for e in mine):
        raise Refused(f"{strategy.name} was rejected")
    results = [e for e in mine if e["kind"] in ("development_result", "attack_result")]
    if len(results) != 2 or not all(e["passed"] for e in results):
        raise Refused(f"{strategy.name} has not passed development history")
    if any({k: e[k] for k in _stamp()} != _stamp() for e in results):
        raise Refused("the engine or the thresholds changed since the development test")
    critics = [e for e in mine if e["kind"] == "critic"]
    if not critics or any(e["fatal"] for e in critics):
        raise Refused(f"{strategy.name} has not survived the critic")

    sealed = ledger.of_kind("vault_sealed", entries)
    if not sealed or sealed[-1]["fingerprint"] != vault.fingerprint():
        raise Refused("the vault is not the one recorded in the log")

    look = ledger.locked_looks(entries) + 1
    ledger.append("locked_look_opened", **identity, **_stamp(), look=look)
    history, costs = [segments.locked()], cost_models.load()
    try:
        weights = make_weights(strategy.code, strategy.params, history, check=True)
        base = evaluate(weights, history, costs)
        best = attacks.best_coin(base, weights, history)
        checks = gates.locked(
            base,
            attacks.without_coin(strategy.code, strategy.params, history, costs, best),
            evaluate(weights, history, costs.times(thresholds.load()["attacks"]["cost_multiplier"])),
            look,
        )
    except Exception as e:  # the look is spent either way
        # Only the kind of error: its text could carry locked data out.
        _verdict(strategy, REJECTED, f"locked slice: the test could not finish: {type(e).__name__}")
        return False
    ok = gates.passed(checks)
    ledger.append(
        "locked_result", **identity, **_stamp(), look=look, passed=ok,
        checks=[c.as_dict() for c in checks], summary=base.summary(),
    )
    _verdict(strategy, PASSED_HISTORY if ok else REJECTED,
             "passed the locked slice" if ok else f"locked slice: {_failed_names(checks)}")
    return ok


def close_interrupted() -> None:
    """Reject whatever was cut off halfway through a test. The attempt or the look is spent either way."""
    with _one_at_a_time():  # a test that is still running holds this lock
        _close_interrupted(ledger.read())


def _close_interrupted(entries: list[dict]) -> None:
    for verdict in labels(entries).values():
        mine = [e for e in entries if e.get("trial") == verdict["trial"]]
        results = [e for e in mine if e["kind"] in ("development_result", "attack_result")]
        if verdict["label"] != IN_REVIEW:
            continue
        if len(results) < 2:
            reason = "the machine stopped in the middle of the development test"
        elif not all(e["passed"] for e in results):
            reason = "failed on development history"
        elif any(e["kind"] == "critic" and e["fatal"] for e in mine):
            reason = "the critic found a fatal flaw"
        elif any(e["kind"] == "locked_look_opened" for e in mine):
            reason = "locked slice: the machine stopped in the middle of the only look"
        elif any(e.get(k, v) != v for e in results for k, v in _stamp().items()):
            reason = "the engine or the thresholds changed before it reached the locked slice"
        else:
            continue
        identity = {k: mine[0][k] for k in ("strategy", "trial", "code")}
        ledger.append("verdict", **identity, **_stamp(), label=REJECTED, reason=reason)


def labels(entries: list[dict] | None = None) -> dict[str, dict]:
    """Latest verdict for every strategy that has been tested."""
    entries = ledger.read() if entries is None else entries
    out = {}
    for e in entries:
        if e["kind"] == "trial":
            out[e["strategy"]] = {"label": IN_REVIEW, "reason": "", "t": e["t"], "trial": e["trial"]}
        elif e["kind"] == "verdict":
            out[e["strategy"]] = {k: e[k] for k in ("label", "reason", "t", "trial")}
    return out
