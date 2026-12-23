"""The weekly idea search with Claude replaced by canned answers."""

import copy

import pytest

from gauntlet.paper import accounts
from gauntlet.research import claude_client, judge, ledger, pipeline, strategies
from gauntlet.research.claude_client import Budget, ClaudeError

CODE = 'PARAMS = {"size": 0.1}\ndef weights(panel, p):\n    return np.where(panel.alive, p["size"], 0.0)\n'
IDEA = {"name": "My Idea!", "title": "My idea", "summary": "s", "losing_side": "l", "rules": "r",
        "code": CODE}


@pytest.fixture
def claude(monkeypatch, tmp_path):
    """Answers questions from a list; strategies are written to a temporary folder."""
    answers = []

    def ask(prompt, schema, budget):
        budget.calls += 1
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    folder = tmp_path / "strategies"
    (folder / "premium_snapback").mkdir(parents=True)
    for name in ("strategy.py", "RULES.md"):
        (folder / "premium_snapback" / name).write_text(CODE)
    monkeypatch.setattr(strategies, "FOLDER", folder)
    monkeypatch.setattr(claude_client, "ask", ask)
    return answers


def judged(monkeypatch, develops=True, locked=True):
    """Replace the slow tests by fixed outcomes that write the same log entries."""
    def development(s):
        ledger.append("trial", strategy=s.name, trial=strategies.trial_id(s))
        ledger.append("attack_result", strategy=s.name, trial=strategies.trial_id(s))
        if not develops:
            judge._verdict(s, judge.REJECTED, "weak")
        return develops

    def look(s):
        judge._verdict(s, judge.PASSED_HISTORY if locked else judge.REJECTED, "locked slice: p 0.4")
        return locked

    started = []
    monkeypatch.setattr(judge, "test_development", development)
    monkeypatch.setattr(judge, "look_at_locked", look)
    monkeypatch.setattr(accounts, "start", started.append)
    return started


def test_survivor_is_paper_traded(claude, monkeypatch):
    started = judged(monkeypatch)
    claude += [{"ideas": [IDEA]}, {"fatal": False, "argument": "thin"}]
    assert pipeline.run()["results"] == {"my_idea": judge.PASSED_HISTORY}
    assert started == ["my_idea"]


def test_fatal_criticism_stops_before_the_locked_slice(claude, monkeypatch):
    started = judged(monkeypatch)
    claude += [{"ideas": [IDEA]}, {"fatal": True, "argument": "uses tomorrow's price"}]
    assert pipeline.run()["results"] == {"my_idea": judge.REJECTED}
    assert not started


def test_broken_code_gets_one_repair_then_is_dropped(claude, monkeypatch):
    judged(monkeypatch, develops=False)
    broken = {**IDEA, "code": CODE.replace("panel.alive", "panel.secret")}
    claude += [{"ideas": [broken, {**broken, "name": "other"}]}, {"code": CODE}, {"code": "import os"}]
    results = pipeline.run()["results"]
    assert results["my_idea"] == judge.REJECTED and results["other"].startswith("unusable")


def test_an_idea_cut_short_is_finished_next_time(claude, monkeypatch):
    judged(monkeypatch)
    claude += [{"ideas": [IDEA]}, ClaudeError("limit reached")]
    assert "limit reached" in pipeline.run()["reason"]
    monkeypatch.setattr(pipeline, "reason_not_to_run", lambda entries: None)
    claude += [{"fatal": False, "argument": "x"}, {"ideas": []}]
    assert pipeline.run()["results"] == {"my_idea": judge.PASSED_HISTORY}


def test_runs_are_limited_paused_and_switched_off(claude, monkeypatch):
    claude += [{"ideas": []}]
    assert pipeline.run()["ran"]
    assert "weekly limit" in pipeline.run()["reason"]
    failures = [{"kind": "trial"}] * 30
    assert "paused" in pipeline.reason_not_to_run(failures)
    assert pipeline.reason_not_to_run([*failures, {"kind": "resume"}]) is None
    off = copy.deepcopy(pipeline.settings())
    off["research"]["enabled"] = False
    monkeypatch.setattr(pipeline, "settings", lambda: off)
    assert "switched off" in pipeline.reason_not_to_run([])


def test_claude_never_sees_locked_numbers(claude, monkeypatch):
    judged(monkeypatch, locked=False)
    claude += [{"ideas": [IDEA]}, {"fatal": False, "argument": "x"}]
    pipeline.run()
    told = str(pipeline.history_for_prompt(ledger.read()))
    assert "failed on locked history" in told and "0.4" not in told


def test_call_budget_is_a_hard_stop(monkeypatch):
    with pytest.raises(ClaudeError, match="used all"):
        claude_client.ask("hi", {}, Budget(0))
