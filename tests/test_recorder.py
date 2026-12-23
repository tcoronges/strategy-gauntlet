import gzip
import json

import pytest

from gauntlet.config import HOUR_MS, day_ms
from gauntlet.data import backfill, coverage, recorder, store
from gauntlet.data.recorder import HourlyLog, read_lines
from gauntlet.report import status

NOON = day_ms("2027-01-01") + 12 * HOUR_MS


def test_finished_hours_are_compressed_and_nothing_is_lost(tmp_path):
    (tmp_path / "2027-01-01T12.partial").write_bytes(b"left by a crash")
    log = HourlyLog(tmp_path)
    for t in (NOON, NOON + 1, NOON + HOUR_MS, NOON + 2, NOON + 2 * HOUR_MS):  # the clock is set back once
        log.write({"t": t})
    assert sorted(r["t"] - NOON for r in read_lines(tmp_path)) == [0, 1, 2, HOUR_MS, 2 * HOUR_MS]
    assert len(list(tmp_path.glob("*.jsonl"))) == 1 and not list(tmp_path.glob("*.partial"))


def test_a_line_cut_short_costs_only_itself(tmp_path):
    (tmp_path / "2027-01-01T12.jsonl").write_text('{"t": 1}\n{"t": 2, "co')
    HourlyLog(tmp_path).write({"t": NOON})
    assert [r["t"] for r in read_lines(tmp_path)] == [1, NOON]


def test_a_copy_that_does_not_match_keeps_the_original(tmp_path, monkeypatch):
    path = tmp_path / "a.jsonl"
    path.write_text(json.dumps({"t": 1}) + "\n")
    monkeypatch.setattr(gzip, "compress", lambda data: b"")
    with pytest.raises((OSError, EOFError)):
        recorder.compress(path)
    assert path.exists()


def test_a_feed_that_never_changes_is_not_healthy():
    coins = {"A": [1], "B": [2]}
    recorder.report_contexts(coins, {})
    assert status.read("contexts")["ok"]
    recorder.report_contexts(coins, coins)
    assert not status.read("contexts")["ok"]
    recorder.report_contexts({}, coins)
    assert not status.read("contexts")["ok"]


class Venue:
    """Serves rows for given times only."""

    def __init__(self, times):
        self.times = times

    def candles(self, coin, bar, start, end):
        return [{"t": t, **dict.fromkeys("ohlcvn", 1)} for t in self.times if start <= t <= end]

    def funding(self, coin, start, end):
        rows = [t for t in self.times if start <= t <= end][:500]
        return [{"time": t, "fundingRate": "0", "premium": "0"} for t in rows]


def test_rows_the_venue_publishes_late_are_fetched_later():
    start, db = day_ms("2024-09-11"), store.connect()
    hours = [start + k * HOUR_MS for k in range(700)]
    now = hours[-1] + 2 * HOUR_MS
    for available in (hours[:-3], hours):
        backfill.update_candles(db, Venue(available), "A", "1h", now)
        backfill.update_funding(db, Venue(available), "A", now)
    assert db.execute("SELECT COUNT(*) FROM candles").fetchone()[0] == 700
    assert db.execute("SELECT COUNT(*) FROM funding").fetchone()[0] == 700


def test_holes_and_missing_coins_are_reported():
    db, day = store.connect(), 24 * HOUR_MS
    end = NOON // day * day + day
    for coin in ("A", "B"):
        db.execute("INSERT INTO coins VALUES(?,0,3,2)", (coin,))
        for k in range(1, 101):
            db.execute("INSERT INTO candles VALUES(?,'4h',?,1,1,1,1,1,1)", (coin, end - 4 * k * HOUR_MS))
            db.execute("INSERT INTO funding VALUES(?,?,0,0)", (coin, end - k * HOUR_MS))
        for kind in ("4h", "funding"):
            store.set_progress(db, kind, coin, end)
    assert coverage.problems(db, 0, end) == []
    db.execute("DELETE FROM funding WHERE coin='B' AND t>? AND t<?", (end - 90 * HOUR_MS, end - 80 * HOUR_MS))
    assert "most in B" in coverage.problems(db, 0, end)[0]
    db.execute("INSERT INTO coins VALUES('C',0,3,2)")
    assert sum("never downloaded" in p for p in coverage.problems(db, 0, end)) == 2
