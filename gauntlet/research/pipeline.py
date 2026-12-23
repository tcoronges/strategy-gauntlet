"""The weekly idea search: propose, check, test, criticise, and start paper trading survivors."""

import re
import time

from gauntlet.config import DAY_MS, settings
from gauntlet.engine.sandbox import StrategyError, UnsafeCode, check_code, run_strategy
from gauntlet.engine.selfcheck import synthetic_panel
from gauntlet.paper import accounts
from gauntlet.research import claude_client, judge, ledger, prompts, strategies
from gauntlet.research.claude_client import Budget, ClaudeError

RESERVED = {"pipeline_canary"}


def failures_in_a_row(entries: list[dict]) -> int:
    """Ideas tested since the last survivor, or since the owner last resumed the search."""
    count = 0
    for e in entries:
        if e["kind"] == "trial":
            count += 1
        elif e["kind"] == "resume" or (e["kind"] == "verdict" and e["label"] == judge.PASSED_HISTORY):
            count = 0
    return count


def reason_not_to_run(entries: list[dict]) -> str | None:
    cfg = settings()["research"]
    if not cfg["enabled"]:
        return "switched off in config/settings.toml"
    week_ago = int(time.time() * 1000) - 6 * DAY_MS
    recent = [e for e in ledger.of_kind("ai_run_started", entries) if e["t"] > week_ago]
    if len(recent) >= cfg["max_runs_per_week"]:
        return "the weekly limit on runs has been reached"
    failed = failures_in_a_row(entries)
    if failed >= cfg["pause_after_failures"]:
        return f"paused: {failed} ideas in a row without a survivor"
    return None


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
    except (UnsafeCode, StrategyError, SyntaxError, ValueError) as e:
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
    """From a passed development test to the end: critic, locked look, paper account."""
    if criticise(strategy, budget) and judge.look_at_locked(strategy):
        accounts.start(strategy.name)
    return judge.labels()[strategy.name]["label"]


def judge_idea(strategy: strategies.Strategy, budget: Budget) -> str:
    return finish(strategy, budget) if judge.test_development(strategy) else judge.REJECTED


def waiting_for_critic(entries: list[dict]) -> list[str]:
    """Ideas that passed development in an earlier run that was cut short before the critic."""
    out = []
    for name, verdict in judge.labels(entries).items():
        kinds = {e["kind"] for e in entries if e.get("trial") == verdict["trial"]}
        if verdict["label"] == judge.IN_REVIEW and "attack_result" in kinds and "critic" not in kinds:
            out.append(name)
    return out


def run(count: int | None = None) -> dict:
    """One search. Returns a summary for the weekly report."""
    entries = ledger.read()
    if reason := reason_not_to_run(entries):
        return {"ran": False, "reason": reason, "results": {}}
    cfg = settings()["research"]
    budget = Budget(cfg["max_claude_calls_per_run"])
    ledger.append("ai_run_started", limit_calls=budget.calls_left)
    results, note = {}, ""
    try:
        for name in waiting_for_critic(entries):
            results[name] = finish(strategies.load(name), budget)
        example = (strategies.FOLDER / "premium_snapback" / "strategy.py").read_text()
        prompt = prompts.ideas(count or cfg["ideas_per_run"], history_for_prompt(entries), example)
        proposed = claude_client.ask(prompt, prompts.IDEAS, budget)["ideas"][: count or cfg["ideas_per_run"]]
        for idea in proposed:
            try:
                name = clean_name(idea["name"])
                code = working_code(idea, budget)
            except UnsafeCode as e:
                results[idea["name"][:40]] = f"unusable: {e}"
                continue
            if code is None:
                results[name] = "unusable: the code could not be made to run"
                continue
            if earlier := judge.already_tested(strategies.Strategy(name, code, ""), ledger.read()):
                results[name] = f"unusable: the same rules as {earlier}"
                continue
            results[name] = judge_idea(save(name, idea, code), budget)
    except ClaudeError as e:
        note = f"stopped early: {e}"
    ledger.append("ai_run_finished", usage=budget.as_dict(), results=results, note=note)
    return {"ran": True, "reason": note, "results": results, "usage": budget.as_dict()}
