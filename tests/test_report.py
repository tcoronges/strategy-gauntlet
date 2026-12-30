import importlib.util
import json
import os
import subprocess
import time

import pytest
from helpers import open_account

from gauntlet import config
from gauntlet import weekly as job
from gauntlet.config import REPO
from gauntlet.paper import db as records
from gauntlet.report import backup, health, status, summary, weekly
from gauntlet.research import ledger


@pytest.fixture
def watchdog():
    spec = importlib.util.spec_from_file_location("watchdog", REPO / "deploy" / "watchdog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_silent_or_failed_service_is_reported(monkeypatch):
    assert not health.heartbeat("x", "feed", 60).ok
    status.beat("feed")
    assert health.heartbeat("x", "feed", 60).ok
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)
    assert not health.heartbeat("x", "feed", 60).ok
    status.beat("feed", "it broke", ok=False)
    assert not health.heartbeat("x", "feed", 60).ok


def test_health_without_any_data_is_bad_and_does_not_crash():
    checks = {h.name: h.ok for h in health.check()}
    assert not checks["Live prices"] and not checks["Paper trader"] and len(checks) >= 12


def test_the_weekly_search_is_only_overdue_after_its_first_turn(monkeypatch):
    assert not health.weekly_search(8 * 86400).ok  # nothing was ever set up
    ledger.append("earlier_work", attempts=1, ideas=[])
    assert health.weekly_search(8 * 86400).ok
    later = time.time() + 9 * 86400
    monkeypatch.setattr(health.time, "time", lambda: later)
    assert not health.weekly_search(8 * 86400).ok


def test_the_report_gives_reasons_in_plain_words():
    reason = "development history: return above the S&P 500: 0.05 (limit 0.2); "
    reason += "b: -6.6e-05 (limit 1); c: 0 (limit 2)"
    assert weekly.plain_reason(reason) == (
        "it failed 3 checks on development history (return above the S&P 500, b, c)")
    assert weekly.plain_reason(f"{reason}; d (X): 1 (limit 2)").endswith("c, and 1 more)")
    assert weekly.plain_reason("critic: the edge is one coin: PEPE") == "critic: the edge is one coin: PEPE"


def test_a_damaged_trial_log_turns_health_red():
    ledger.append("note", x=1)
    config.LEDGER.write_text(config.LEDGER.read_text().replace('"x": 1', '"x": 2'))
    assert not health.trial_log().ok


def test_report_leads_with_what_is_broken():
    data = summary.collect()
    text = weekly.text(data)
    assert not data["ok"]
    assert text.index("Something is broken") < text.index("Tried this week")
    assert "Nothing is ready for real money" in text


@pytest.fixture
def github(tmp_path, monkeypatch):
    """A local bare repository that stands in for GitHub."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    real = backup.git
    monkeypatch.setattr(backup, "git", lambda *a, **k: real(*a, **k) if k else str(remote))
    return remote


def saved(remote, name):
    done = subprocess.run(["git", "--git-dir", str(remote), "show", f"records:{name}"],
                          capture_output=True, text=True, check=True)
    return done.stdout


def test_backup_reaches_the_remote_and_only_grows(github):
    ledger.append("note", x=1)
    backup.run()
    ledger.append("note", x=2)
    backup.run()
    assert saved(github, "ledger.jsonl") == config.LEDGER.read_text()
    assert json.loads(saved(github, "status.json"))["ok"] is False

    config.LEDGER.unlink()
    config.LEDGER.with_suffix(".head").unlink()
    ledger.append("note", x=3)
    with pytest.raises(backup.BackupError, match="no longer starts"):
        backup.run()
    assert not health.heartbeat("x", "backup", 60).ok


def test_backup_survives_leftovers_of_a_crash(github):
    ledger.append("note", x=1)
    (backup.FOLDER.with_name("backup.new")).mkdir()
    backup.run()
    (backup.FOLDER / ".git" / "index.lock").touch()
    with open(config.LEDGER, "a") as f:
        f.write('{"cut short')
    backup.run()  # the lock makes git fail, so the folder is cloned again
    assert saved(github, "ledger.jsonl").count("\n") == 1 and "cut" not in saved(github, "ledger.jsonl")
    assert saved(github, "ledger.head") == config.LEDGER.with_suffix(".head").read_text()
    assert not (backup.FOLDER / ".git" / "index.lock").exists()


def test_lost_paper_records_never_replace_the_saved_ones(github):
    db = records.connect()
    open_account(db)
    backup.run()
    db.close()
    config.PAPER_DB.unlink()
    with pytest.raises(backup.BackupError, match="missing"):
        backup.run()
    assert '"strategy":"s"' in saved(github, "paper/accounts.jsonl")


def test_accounts_must_exist_run_and_decide_in_time():
    assert not health.paper_records().ok
    ledger.append("paper_start", strategy="s")
    assert "gone" in health.paper_records().detail
    db = records.connect()
    open_account(db, started=int(time.time() * 1000) - 3 * config.DAY_MS)
    assert health.paper_records().ok and not health.missed_decisions().ok
    last = int(time.time() * 1000) // config.bar_ms() * config.bar_ms()
    with db:
        db.executemany("INSERT INTO decisions VALUES('s',?,0,'late','{}')",
                       [(last - k * config.bar_ms(),) for k in range(14)])
    assert not health.missed_decisions().ok
    with db:
        db.execute("UPDATE decisions SET status='on time'")
    assert health.missed_decisions().ok


def test_a_clock_from_the_future_is_not_fresh(monkeypatch):
    status.beat("feed")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - 3600)
    assert not health.heartbeat("x", "feed", 60).ok


def test_one_broken_account_does_not_hide_the_others(monkeypatch):
    db = records.connect()
    open_account(db, "good")
    open_account(db, "bad")
    real = summary.forward.measure
    monkeypatch.setattr(summary.forward, "measure",
                        lambda db, a: 1 / 0 if a["strategy"] == "bad" else real(db, a))
    data = summary.collect()
    assert [a["strategy"] for a in data["accounts"]] == ["good"]
    assert any(h["name"] == "Account bad" and not h["ok"] for h in data["health"])


def test_home_folder_and_line_breaks_stay_out_of_reports():
    status.beat("x", f"cannot open {config.Path.home()}/secret")
    assert "~/secret" in status.read("x")["note"]
    assert weekly.one_line("a\n## fake heading\n b") == "a ## fake heading b"


def test_a_skipped_search_does_not_hide_an_earlier_failure(monkeypatch):
    monkeypatch.setattr(job.judge, "engine_is_proven", lambda: True)
    skipped = {"ran": False, "reason": "the weekly limit on runs has been reached", "results": {}}
    monkeypatch.setattr(job.pipeline, "run", lambda count: skipped)
    assert "weekly limit" in job.search(None)
    status.beat("search", "Claude is not logged in", ok=False)
    with pytest.raises(RuntimeError, match="not logged in"):
        job.search(None)
    monkeypatch.setattr(job.pipeline, "run", lambda count: {**skipped, "reason": "paused: 30 ideas"})
    with pytest.raises(RuntimeError, match="paused"):
        job.search(None)


def test_a_publishing_failure_is_gone_once_publishing_works(monkeypatch):
    def fail():
        raise RuntimeError("GitHub is down")

    monkeypatch.setattr(job, "search", lambda count: "tested 1 ideas")
    monkeypatch.setattr(job.weekly, "write", lambda: None)
    monkeypatch.setattr(job.backup, "run", lambda: None)
    monkeypatch.setattr(job, "publish_ideas", fail)
    with pytest.raises(SystemExit, match="GitHub is down"):
        job.run()
    assert status.read("search")["ok"] and not status.read("weekly")["ok"]
    monkeypatch.setattr(job, "publish_ideas", lambda: None)
    job.run()
    assert status.read("weekly")["ok"]


def test_an_empty_trial_log_is_not_healthy():
    assert not health.trial_log().ok
    ledger.append("note", x=1)
    assert health.trial_log().ok


def test_watchdog_fails_on_old_or_bad_status(watchdog):
    good = {"t": 1000 * 3600, "health": [{"name": "a", "ok": True, "detail": ""}]}
    assert watchdog.problems(good, 1010 * 3600) == []
    assert "hours old" in watchdog.problems(good, 1015 * 3600)[0]
    bad = {**good, "health": [{"name": "Live prices", "ok": False, "detail": "dead"}]}
    assert watchdog.problems(bad, 1010 * 3600) == ["Live prices: dead"]


def test_each_idea_is_reported_once_and_none_is_missed():
    data, hour = summary.collect(), 3_600_000
    idea = {"title": "Old idea", "label": "rejected", "reason": "", "development": None}

    def shown(age):
        data["strategies"] = [{**idea, "tested": data["t"] - age * hour}]
        return "Old idea" in weekly.text(data)

    def report(age):
        written = data["t"] - age * hour
        file = config.REPORTS_DIR / f"{config.iso(written)[:10]}.md"
        file.write_text("x")
        os.utime(file, (written / 1000, written / 1000))

    assert shown(167) and not shown(169)
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report(336)
    assert shown(335)  # no report came out last week
    report(166)
    assert shown(165) and not shown(167)
    report(72)
    report(0)
    assert shown(143) and not shown(145)  # an extra report in between does not shorten the week
