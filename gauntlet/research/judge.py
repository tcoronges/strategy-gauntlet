"""Decide a strategy's fate. The only module that opens the locked slice.

Order of play:
  1. development test (logged as an attempt, which raises the bar for everyone after it)
  2. attacks on that result
  3. a critic argues that the result is fake (recorded with `record_critic`)
  4. one logged look at the locked slice

Labels: rejected, passed history, paper trading, ready for a small real-money test.
"""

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


def _stamp() -> dict:
    return {"rules": thresholds.rules_hash(), "engine": thresholds.engine_hash()}


def _identity(strategy: Strategy) -> dict:
    return {"strategy": strategy.name, "trial": trial_id(strategy), "code": strategy.fingerprint}


def _verdict(strategy: Strategy, label: str, reason: str) -> None:
    ledger.append("verdict", **_identity(strategy), **_stamp(), label=label, reason=reason)


def require_engine_checks() -> None:
    """Refuse to judge anything with an engine that has not passed its own checks."""
    done = [e for e in ledger.of_kind("engine_check") if e["engine"] == thresholds.engine_hash()]
    if not done or not done[-1]["passed"]:
        raise Refused("run `python -m gauntlet.engine.selfcheck` first: this engine version is unproven")


def _failed_names(checks: list[gates.Check]) -> str:
    return "; ".join(f"{c.name}: {c.value:.4g} (limit {c.limit:.4g})" for c in checks if not c.passed)


def test_development(strategy: Strategy) -> bool:
    """Development test and attacks. Returns whether the strategy is still alive."""
    require_engine_checks()
    identity = _identity(strategy)
    if any(e["trial"] == identity["trial"] for e in ledger.of_kind("trial")):
        raise Refused(f"{strategy.name} was already tested; change nothing and read the log instead")
    history, costs = segments.development(), cost_models.load()
    # The attempt is logged before it runs, so a crash or an unwanted result still counts.
    ledger.append("trial", **identity, **_stamp(), params=strategy.params)
    attempts = ledger.attempts()
    try:
        weights = make_weights(strategy.code, strategy.params, history, check=True)
    except Exception as e:  # any failure of untrusted code rejects it
        _verdict(strategy, REJECTED, f"invalid: {type(e).__name__}: {e}")
        return False
    base = evaluate(weights, history, costs)
    checks = gates.development(base, attempts)
    ledger.append(
        "development_result", **identity, **_stamp(), attempts=attempts, passed=gates.passed(checks),
        checks=[c.as_dict() for c in checks], summary=base.summary(),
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
    require_engine_checks()
    entries, identity = ledger.read(), _identity(strategy)
    mine = [e for e in entries if e.get("trial") == identity["trial"]]
    if any(e["kind"] == "locked_look_opened" and e["strategy"] == strategy.name for e in entries):
        raise Refused(f"{strategy.name} has already used its one look")
    if any(e["kind"] == "verdict" and e["label"] == REJECTED for e in mine):
        raise Refused(f"{strategy.name} was rejected")
    results = [e for e in mine if e["kind"] in ("development_result", "attack_result")]
    if len(results) != 2 or not all(e["passed"] for e in results):
        raise Refused(f"{strategy.name} has not passed development history")
    if any({k: e[k] for k in _stamp()} != _stamp() for e in results):
        raise Refused("the engine or the thresholds changed since the development test")
    if not any(e["kind"] == "critic" for e in mine):
        raise Refused(f"{strategy.name} has not been through the critic")

    sealed = ledger.of_kind("vault_sealed", entries)
    if not sealed or sealed[-1]["fingerprint"] != vault.fingerprint():
        raise Refused("the vault is not the one recorded in the log")

    look = ledger.locked_looks(entries) + 1
    ledger.append("locked_look_opened", **identity, **_stamp(), look=look)
    history, costs = [segments.locked()], cost_models.load()
    try:
        weights = make_weights(strategy.code, strategy.params, history, check=True)
    except Exception as e:  # the look is spent either way
        _verdict(strategy, REJECTED, f"invalid on the locked slice: {type(e).__name__}: {e}")
        return False
    base = evaluate(weights, history, costs)
    checks = gates.locked(
        base,
        evaluate(weights, history, costs, without_coin=attacks.best_coin(base)),
        evaluate(weights, history, costs.times(thresholds.load()["attacks"]["cost_multiplier"])),
        look,
    )
    ok = gates.passed(checks)
    ledger.append(
        "locked_result", **identity, **_stamp(), look=look, passed=ok,
        checks=[c.as_dict() for c in checks], summary=base.summary(),
    )
    _verdict(strategy, PASSED_HISTORY if ok else REJECTED,
             "passed the locked slice" if ok else f"locked slice: {_failed_names(checks)}")
    return ok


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
