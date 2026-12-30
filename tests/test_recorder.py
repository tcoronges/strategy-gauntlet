import gzip
import http.client
import json
import time

import pytest

from gauntlet.config import HOUR_MS, day_ms, locked_range
from gauntlet.data import backfill, client, coverage, recorder, store
from gauntlet.data.client import ApiError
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


def test_btc_and_eth_must_be_nearly_complete():
    db, end = store.connect(), NOON // (4 * HOUR_MS) * 4 * HOUR_MS
    for coin in ("BTC", *(f"C{i}" for i in range(20))):
        db.execute("INSERT INTO coins VALUES(?,0,3,2)", (coin,))
        for k in range(1, 101):
            db.execute("INSERT INTO candles VALUES(?,'4h',?,1,1,1,1,1,1)", (coin, end - 4 * k * HOUR_MS))
            db.execute("INSERT INTO funding VALUES(?,?,0,0)", (coin, end - k * HOUR_MS))
        for kind in ("4h", "funding"):
            store.set_progress(db, kind, coin, end)
    for coin in ("BTC", "C1"):
        db.execute("DELETE FROM funding WHERE coin=? AND t IN (?,?)",
                   (coin, end - 50 * HOUR_MS, end - 60 * HOUR_MS))
    assert coverage.problems(db, 0, end) == ["funding: BTC misses 2 of 100 rows"]
    db.execute("DELETE FROM funding WHERE coin='BTC' AND t>?", (end - 40 * HOUR_MS,))
    assert "funding: BTC is not up to date" in coverage.problems(db, 0, end)


def test_one_failing_download_does_not_stop_the_others():
    done, failed = [], []

    def update(coin, now):
        if coin == "B":
            raise ApiError("no answer")
        done.append(coin)

    backfill.each(["A", "B", "C"], update, failed, "funding")
    assert done == ["A", "C"] and failed == ["B funding: no answer"]


def test_a_failing_extra_venue_does_not_stop_the_main_one(tmp_path):
    class Api:
        def contexts(self, dex, retries=None):
            if dex:
                raise TypeError("an empty answer")
            return [{"name": "BTC"}], [{"markPx": "1"}]

    assert "BTC" in recorder.record_contexts(Api(), HourlyLog(tmp_path))


def test_compression_survives_a_damaged_or_finished_copy(tmp_path):
    plain, packed = tmp_path / "2027-01-01T12.jsonl", tmp_path / "2027-01-01T12.jsonl.gz"
    plain.write_text('{"t": 1}\n')
    packed.write_bytes(gzip.compress(b'{"t": 1}\n'))  # the crash came just before the original was removed
    recorder.compress(plain)
    assert [r["t"] for r in read_lines(tmp_path)] == [1]
    plain.write_text('{"t": 2}\n')
    broken = bytearray(gzip.compress(json.dumps(list(range(500))).encode()))
    broken[20:60] = b"x" * 40
    packed.write_bytes(broken)
    assert list(read_lines(tmp_path)) == [{"t": 2}]
    recorder.compress(plain)
    assert [r["t"] for r in read_lines(tmp_path)] == [2] and list(tmp_path.glob("*.damaged"))


def test_a_disk_error_while_compressing_does_not_stop_recording(tmp_path, monkeypatch):
    log = HourlyLog(tmp_path)
    log.write({"t": NOON})

    def full(path):
        raise OSError("no space")

    monkeypatch.setattr(recorder, "compress", full)
    log.write({"t": NOON + HOUR_MS})
    assert len(list(read_lines(tmp_path))) == 2


def test_an_answer_cut_short_is_an_api_error(monkeypatch):
    def cut(*a):
        raise http.client.IncompleteRead(b"[]", 498)

    monkeypatch.setattr(client, "post_json", cut)
    with pytest.raises(ApiError):
        client.Hyperliquid(retries=1).candles("A", "4h", 0, HOUR_MS)


def test_locked_rows_in_the_vault_are_not_missing(monkeypatch):
    db, start, end = store.connect(), *locked_range()
    day = 24 * HOUR_MS
    outside = [*range(start - 50 * day, start, HOUR_MS), *range(end, end + 50 * day, HOUR_MS)]
    db.executemany("INSERT INTO funding(coin, t) VALUES('BTC', ?)", [(t,) for t in outside])
    for sealed, missing in ((False, (end - start) // HOUR_MS), (True, 0)):
        monkeypatch.setattr(coverage, "is_sealed", lambda sealed=sealed: sealed)
        assert coverage.missing_rows(db, "funding", start - 50 * day, end + 50 * day)["BTC"][1] == missing


def test_a_delisted_coin_is_asked_for_until_its_last_bar_is_surely_in(monkeypatch):
    now, asked = int(time.time() * 1000), []
    db = store.connect()
    for coin, age in (("NEW", 72), ("OLD", 24 * 15)):
        for kind in (*backfill.BARS, "funding"):
            store.set_progress(db, kind, coin, now - age * HOUR_MS)
    universe = [{"name": c, "isDelisted": True, "maxLeverage": 3, "szDecimals": 1} for c in ("NEW", "OLD")]
    store.save_coins(db, universe)
    db.commit()
    monkeypatch.setattr(backfill, "Hyperliquid",
                        lambda **k: type("Venue", (), {"contexts": lambda self: (universe, [])})())
    monkeypatch.setattr(backfill, "update_benchmark", lambda *a: None)
    monkeypatch.setattr(backfill, "each", lambda coins, *a: asked.append(coins))
    backfill.run()
    assert asked == [["NEW"]] * 4
