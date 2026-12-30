"""The weekly idea search: propose, check, test, criticise, and start paper trading survivors."""

import contextlib
import re
import time

from gauntlet.config import DAY_MS, settings
from gauntlet.engine.sandbox import UnsafeCode, check_code, run_strategy
from gauntlet.engine.selfcheck import synthetic_panel
from gauntlet.paper import accounts
from gauntlet.research import claude_client, judge, ledger, prompts, strategies, usage
from gauntlet.research.claude_client import Budget, ClaudeError

RESERVED = {"pipeline_canary"}


def failures_in_a_row(entries: list[dict]) -> int:
    """Ideas that failed since the last survivor, or since the owner last resumed the search.

    An idea still in review has not failed. Counting it could pause the search before it is finished.
    """
    in_review = {v["trial"] for v in judge.labels(entries).values() if v["label"] == judge.IN_REVIEW}
    count = 0
    for e in entries:
        if e["kind"] == "trial" and e["trial"] not in in_review:
            count += 1
        elif e["kind"] == "resume" or (e["kind"] == "verdict" and e["label"] == judge.PASSED_HISTORY):
            count = 0
    return count


def reason_to_pause(entries: list[dict]) -> str | None:
    failed = failures_in_a_row(entries)
    if failed >= settings()["research"]["pause_after_failures"]:
        return f"paused: {failed} ideas in a row without a survivor"
    return None


def reason_not_to_run(entries: list[dict]) -> str | None:
    cfg = settings()["research"]
    if not cfg["enabled"]:
        return "switched off in config/settings.toml"
    week_ago = int(time.time() * 1000) - 6 * DAY_MS
    recent = [e for e in ledger.of_kind("ai_run_started", entries) if e["t"] > week_ago]
    if len(recent) >= cfg["max_runs_per_week"]:
        return "the weekly limit on runs has been reached"
    return reason_to_pause(entries)


def history_for_prompt(entries: list[dict]) -> list[dict]:
    """What was tried and how it ended. Never includes numbers from the locked slice."""
    earlier = [{"idea": i, "result": "failed before this project"}
               for e in ledger.of_kind("earlier_work", entries) for i in e["ideas"]]
    tested = []
    for name, verdict in judge.labels(entries).items():
        reason = verdict["reason"]
        if reason.startswith("locked slice"):
            reason = "failed on locked history"
        about = strategies.load(name).rules.split("**Rules")[0].strip() if name in strategies.names() else ""
        tested.append(
            {"idea": name, "about": about[:600], "label": verdict["label"], "reason": reason[:400]}
        )
    return earlier + tested


def clean_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]
    if not slug or slug in RESERVED or slug in strategies.names():
        slug = f"{slug or 'idea'}_{time.strftime('%Y%m%d')}"
    if slug in strategies.names():
        raise UnsafeCode(f"the name {slug} is taken")
    return slug


def problem_with(code: str) -> str | None:
    """Check that the file is allowed and runs, on made-up prices so that nothing can be learned."""
    try:
        check_code(code)
        run_strategy(code, strategies.read_params(code), synthetic_panel(0.0, bars=700, coins=30))
    except Exception as e:  # anything at all that this code can cause is the code's problem
        return f"{type(e).__name__}: {e}"
    return None


def working_code(idea: dict, budget: Budget) -> str | None:
    """The idea's code, after at most one repair."""
    problem = problem_with(idea["code"])
    if problem is None:
        return idea["code"]
    fixed = claude_client.ask(prompts.repair(idea["code"], problem), prompts.REPAIR, budget)["code"]
    return fixed if problem_with(fixed) is None else None


def save(name: str, idea: dict, code: str) -> strategies.Strategy:
    folder = strategies.FOLDER / name
    folder.mkdir()
    (folder / "strategy.py").write_text(code.strip() + "\n")
    (folder / "RULES.md").write_text(
        f"# {idea['title']}\n\n**Idea.** {idea['summary']}\n\n"
        f"**Who is on the losing side, and why they will keep losing.** {idea['losing_side']}\n\n"
        f"**Rules, checked every 4 hours at the bar close**\n\n{idea['rules']}\n\n"
        f"*Proposed by the automated idea search on {time.strftime('%Y-%m-%d')}.*\n"
    )
    return strategies.load(name)


def criticise(strategy: strategies.Strategy, budget: Budget) -> bool:
    """A fresh Claude session argues against the result. Returns whether the strategy lives on."""
    trial = strategies.trial_id(strategy)
    shown = ("attempts", "checks", "summary", "neighbours", "capacity")
    results = {
        e["kind"]: {k: v for k, v in e.items() if k in shown}
        for e in ledger.read()
        if e.get("trial") == trial and e["kind"] in ("development_result", "attack_result")
    }
    answer = claude_client.ask(prompts.critic(strategy.rules, strategy.code, results), prompts.CRITIC, budget)
    return judge.record_critic(strategy, bool(answer["fatal"]), answer["argument"])


def finish(strategy: strategies.Strategy, budget: Budget) -> str:
    """From a passed development test to the end. Continues wherever an earlier run stopped."""
    def label() -> str:
        return judge.labels()[strategy.name]["label"]

    trial = strategies.trial_id(strategy)
    if not any(e["kind"] == "critic" and e["trial"] == trial for e in ledger.read()):
        criticise(strategy, budget)
    if label() == judge.IN_REVIEW:
        judge.look_at_locked(strategy)
    if label() == judge.PASSED_HISTORY:
        accounts.start(strategy.name)
    return label()


def judge_idea(strategy: strategies.Strategy, budget: Budget) -> str:
    return finish(strategy, budget) if judge.test_development(strategy) else judge.REJECTED


def unfinished() -> list[str]:
    """Ideas that an earlier run left alive between two steps."""
    judge.close_interrupted()
    alive = (judge.IN_REVIEW, judge.PASSED_HISTORY)
    return [name for name, verdict in judge.labels().items() if verdict["label"] in alive]


def test_proposal(idea: dict, budget: Budget) -> tuple[str, str]:
    """Take one proposed idea through everything. Returns its name and how it ended."""
    name = clean_name(str(idea["name"]))
    code = working_code(idea, budget)
    if code is None:
        return name, "unusable: the code could not be made to run"
    if earlier := judge.already_tested(strategies.Strategy(name, code, ""), ledger.read()):
        return name, f"unusable: the same rules as {earlier}"
    return name, judge_idea(save(name, idea, code), budget)


def attempt(step):
    """One bad idea must not end the search. Without Claude there is no search, so that error goes on."""
    try:
        return step()
    except (ClaudeError, usage.LimitReached, usage.Unreadable):
        raise
    except Exception as e:
        return f"unusable: {type(e).__name__}: {e}"[:300]


def search(count: int, budget: Budget, results: dict[str, str]) -> None:
    for name in unfinished():
        results[name] = attempt(lambda name=name: finish(strategies.load(name), budget))
    if reason_to_pause(ledger.read()):
        return  # finishing those brought the count to the limit
    example = (strategies.FOLDER / "premium_snapback" / "strategy.py").read_text()
    prompt = prompts.ideas(count, history_for_prompt(ledger.read()), example)
    for idea in claude_client.ask(prompt, prompts.IDEAS, budget)["ideas"][:count]:
        outcome = attempt(lambda idea=idea: test_proposal(idea, budget))
        name, result = outcome if isinstance(outcome, tuple) else (str(idea.get("name"))[:40], outcome)
        results[name] = result


def run(count: int | None = None) -> dict:
    """One search. Returns a summary for the weekly report."""
    entries = ledger.read()
    if reason := reason_not_to_run(entries):
        return {"ran": False, "reason": reason, "results": {}}
    judge.require_testable()
    cfg = settings()["research"]
    earlier = [e["usage"]["limits"] for e in ledger.of_kind("ai_run_finished", entries)]
    try:
        budget = Budget(cfg["max_claude_calls_per_run"], usage.Meter(claude_client.limits(), earlier))
        budget.meter.require_room()
    except usage.LimitReached as e:
        return {"ran": False, "reason": str(e), "results": {}}
    ledger.append("ai_run_started", limit_calls=budget.calls_left)
    results: dict[str, str] = {}
    note, limited = "stopped by an error", False
    try:
        search(count or cfg["ideas_per_run"], budget, results)
        note = ""
    except usage.LimitReached as e:
        note, limited = f"stopped early: {e}", True
    except ClaudeError as e:
        note = f"stopped early: {e}"
    finally:
        with contextlib.suppress(ClaudeError, usage.LimitReached, usage.Unreadable):
            budget.meter.update(claude_client.limits())  # so that the last question counts too
        ledger.append("ai_run_finished", usage=budget.as_dict(), results=results, note=note)
    return {"ran": True, "limited": limited, "reason": note, "results": results, "usage": budget.as_dict()}
