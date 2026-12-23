import importlib.util
import json
import subprocess
import time

import pytest

from gauntlet import config
from gauntlet.config import REPO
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
    monkeypatch.setattr(health, "git", lambda *a: str(remote))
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


def test_watchdog_fails_on_old_or_bad_status(watchdog):
    good = {"t": 1000 * 3600, "health": [{"name": "a", "ok": True, "detail": ""}]}
    assert watchdog.problems(good, 1010 * 3600) == []
    assert "hours old" in watchdog.problems(good, 1040 * 3600)[0]
    bad = {**good, "health": [{"name": "Live prices", "ok": False, "detail": "dead"}]}
    assert watchdog.problems(bad, 1010 * 3600) == ["Live prices: dead"]
