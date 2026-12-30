"""The weekly idea search with Claude replaced by canned answers."""

import copy

import pytest

from gauntlet.paper import accounts
from gauntlet.research import claude_client, judge, ledger, pipeline, strategies, usage
from gauntlet.research.claude_client import Budget, ClaudeError

CODE = 'PARAMS = {"size": 0.1}\ndef weights(panel, p):\n    return np.where(panel.alive, p["size"], 0.0)\n'
IDEA = {"name": "My Idea!", "title": "My idea", "summary": "s", "losing_side": "l", "rules": "r",
        "code": CODE}


def limits(used):
    return {w: {"used": used, "resets": 10**10} for w in usage.WINDOWS}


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
    monkeypatch.setattr(claude_client, "limits", lambda: limits(0.5))
    return answers


def judged(monkeypatch, develops=True, locked=True):
    """Replace the slow tests by fixed outcomes that write the same log entries."""
    def development(s):
        ledger.append("trial", **judge._identity(s))
        for kind in ("development_result", "attack_result"):
            ledger.append(kind, **judge._identity(s), passed=develops)
        if not develops:
            judge._verdict(s, judge.REJECTED, "weak")
        return develops

    def look(s):
        judge._verdict(s, judge.PASSED_HISTORY if locked else judge.REJECTED, "locked slice: p 0.4")
        return locked

    started = []
    monkeypatch.setattr(judge, "test_development", development)
    monkeypatch.setattr(judge, "require_testable", lambda: None)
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


def test_the_share_of_the_limits_is_enforced_before_and_during_a_run(claude, monkeypatch):
    judged(monkeypatch)
    monkeypatch.setattr(claude_client, "limits", lambda: limits(0.95))
    outcome = pipeline.run()
    assert not outcome["ran"] and "kept for the owner" in outcome["reason"]
    assert not ledger.of_kind("ai_run_started")  # the run is not used up
    monkeypatch.setattr(claude_client, "limits", lambda: limits(0.5))
    claude += [{"ideas": [IDEA]}, usage.LimitReached("the machine has used 18% of the weekly Claude limit")]
    outcome = pipeline.run()
    assert outcome["limited"] and "18%" in outcome["reason"]
    assert ledger.of_kind("ai_run_finished")[-1]["usage"]["limits"]["seven_day"]["share"] == 0.0


def test_an_idea_cut_short_is_finished_next_time(claude, monkeypatch):
    judged(monkeypatch)
    claude += [{"ideas": [IDEA]}, ClaudeError("limit reached")]
    assert "limit reached" in pipeline.run()["reason"]
    monkeypatch.setattr(pipeline, "reason_not_to_run", lambda entries: None)
    claude += [{"fatal": False, "argument": "x"}, {"ideas": []}]
    assert pipeline.run()["results"] == {"my_idea": judge.PASSED_HISTORY}


def test_every_half_finished_idea_is_picked_up(claude, monkeypatch):
    started = judged(monkeypatch)
    steps = [("trial", {}), ("development_result", {"passed": True}), ("attack_result", {"passed": True}),
             ("critic", {"fatal": False}), ("locked_look_opened", {})]
    for count in range(1, 6):
        s = pipeline.save(f"idea{count}", {**IDEA, "title": str(count)}, CODE.replace("0.1", f"0.{count}"))
        for kind, body in steps[:count]:
            ledger.append(kind, **judge._identity(s), **body)
    claude += [{"fatal": False, "argument": "x"}, {"ideas": []}]
    results = pipeline.run()["results"]
    assert set(results) == set(started) == {"idea3", "idea4"}
    labels = judge.labels()
    assert [labels[f"idea{k}"]["label"] for k in (1, 2, 5)] == [judge.REJECTED] * 3
    assert labels["idea5"]["reason"].startswith("locked slice")


@pytest.mark.parametrize("params", ["[1]", "5", '{"a": "x"}', '{"a": [1]}', "{[]: 1}", "x"])
def test_malformed_ideas_do_not_end_the_search(claude, monkeypatch, params):
    judged(monkeypatch)
    bad = {**IDEA, "code": CODE.replace('{"size": 0.1}', params)}
    claude += [{"ideas": [bad, {**IDEA, "name": "fine"}]}, {"code": "import os"},
               {"fatal": False, "argument": "x"}]
    results = pipeline.run()["results"]
    assert results["my_idea"].startswith("unusable") and results["fine"] == judge.PASSED_HISTORY
    assert ledger.of_kind("ai_run_finished")[-1]["note"] == ""


def test_a_machine_that_cannot_test_does_not_ask_for_ideas(claude):
    with pytest.raises(judge.Refused):
        pipeline.run()
    assert not ledger.of_kind("ai_run_started")


def test_runs_are_limited_paused_and_switched_off(claude, monkeypatch):
    judged(monkeypatch)
    claude += [{"ideas": []}]
    assert pipeline.run()["ran"]
    assert "weekly limit" in pipeline.run()["reason"]
    idea = {"strategy": "s", "trial": "x", "t": 0}
    failures = [{**idea, "kind": "trial"}] * 30 + [{**idea, "kind": "verdict", "label": judge.REJECTED,
                                                    "reason": ""}]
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
        claude_client.ask("hi", {}, Budget(0, usage.Meter(limits(0.0))))


def test_an_idea_that_cannot_be_finished_does_not_block_new_ones(claude, monkeypatch):
    judged(monkeypatch)
    s = pipeline.save("stuck", {**IDEA, "title": "x"}, CODE.replace("0.1", "0.3"))
    judge.test_development(s)
    (strategies.FOLDER / "stuck" / "strategy.py").unlink()
    claude += [{"ideas": [IDEA]}, {"fatal": False, "argument": "x"}]
    results = pipeline.run()["results"]
    assert results["stuck"].startswith("unusable") and results["my_idea"] == judge.PASSED_HISTORY


def test_an_idea_in_review_is_not_counted_as_a_failure():
    entries = []
    for i in range(3):
        entries.append({"kind": "trial", "strategy": f"s{i}", "trial": str(i), "t": 0})
        if i < 2:
            entries.append({"kind": "verdict", "strategy": f"s{i}", "trial": str(i), "t": 0,
                            "label": judge.REJECTED, "reason": ""})
    assert pipeline.failures_in_a_row(entries) == 2


def test_an_interrupted_test_can_bring_the_search_to_its_pause(claude, monkeypatch):
    judged(monkeypatch)
    s = pipeline.save("stuck", {**IDEA, "title": "x"}, CODE)
    ledger.append("trial", **judge._identity(s))
    one = copy.deepcopy(pipeline.settings())
    one["research"]["pause_after_failures"] = 1
    monkeypatch.setattr(pipeline, "settings", lambda: one)
    out = pipeline.run()  # Claude has no answers ready, so asking for ideas would fail
    assert out["ran"] and out["reason"] == "" and out["results"] == {}
    assert "paused" in pipeline.reason_to_pause(ledger.read())


def test_a_full_account_skips_the_search_without_an_alarm(claude, monkeypatch):
    def used_up():
        raise usage.LimitReached("paid extra usage")

    judged(monkeypatch)
    monkeypatch.setattr(claude_client, "limits", used_up)
    assert pipeline.run() == {"ran": False, "reason": "paid extra usage", "results": {}}
