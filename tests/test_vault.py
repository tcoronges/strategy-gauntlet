import numpy as np
import pytest

from gauntlet.config import HOUR_MS, bar_ms, day_ms, locked_range, settings
from gauntlet.data import panel as panels
from gauntlet.data import store, vault
from gauntlet.engine import segments

DAY = 24 * HOUR_MS


@pytest.fixture
def sealed():
    """Two coins and a rising index over the whole period, with the locked slice sealed."""
    start, end = day_ms(settings()["data"]["history_start"]), day_ms(settings()["locked"]["development_end"])
    db = store.connect()
    for coin in ("BTC", "AAA"):
        bars = range(start, end, bar_ms())
        db.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
                       [(coin, "4h", t, 1, 1, 1, 1, 1, 1) for t in bars])
        db.executemany("INSERT INTO funding VALUES(?,?,?,?)",
                       [(coin, t, 0.001, 0.0) for t in range(start, end + 1, HOUR_MS)])
    weekdays = [t for t in range(start - 9 * DAY, end, DAY) if (t // DAY + 3) % 7 < 5]
    closes = [(t, 100 * 1.0005**i) for i, t in enumerate(weekdays)]
    db.executemany("INSERT INTO benchmark VALUES(?,?)", closes)
    db.commit()
    db.close()
    vault.seal()


def test_locked_rows_cannot_come_back(sealed):
    start, _ = locked_range()
    db = store.connect()
    store.save_funding(db, "AAA", [{"time": start + HOUR_MS, "fundingRate": "1", "premium": "1"}])
    db.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
                   [("AAA", "4h", start, 9, 9, 9, 9, 9, 9)])
    db.commit()
    assert store.locked_rows(db) == 0


def test_development_never_contains_the_locked_slice(sealed):
    start, end = locked_range()
    for segment in segments.development():
        assert not ((segment.panel.t >= start) & (segment.panel.t < end)).any()


def test_nothing_runs_before_sealing():
    store.connect().close()
    with pytest.raises(segments.NotSealed):
        segments.development()


def test_sealing_does_not_disturb_the_benchmark(sealed):
    after = segments.development()[1]
    assert np.abs(after.sp500).max() < 0.0006


def test_locked_segment_has_each_settlement_once(sealed):
    panel = segments.locked().panel
    known = np.flatnonzero(np.isfinite(panel.close[:, 0]))[1:]
    assert panel.funding[known] == pytest.approx(0.004)
    assert np.isfinite(panel.premium[known]).all()


def test_a_hole_in_the_benchmark_is_an_error(sealed):
    db = store.connect()
    db.execute("DELETE FROM benchmark WHERE t>? AND t<?", (day_ms("2026-10-01"), day_ms("2026-10-12")))
    db.commit()
    with pytest.raises(ValueError, match="hole"):
        panels.benchmark_series([store.config.MARKET_DB], np.array([day_ms("2026-10-11")]))
