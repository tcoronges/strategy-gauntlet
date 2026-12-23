from gauntlet.data import store


def test_merge_joins_rows_and_keeps_the_later_progress(tmp_path):
    here, there = store.connect(tmp_path / "a.db"), store.connect(tmp_path / "b.db")
    for db, t, progress in ((here, 1, {"AAA": 50, "BBB": 5}), (there, 2, {"AAA": 9, "BBB": 60, "CCC": 7})):
        db.execute("INSERT INTO funding VALUES('AAA', ?, 0.1, 0.2)", (t,))
        for coin, next_t in progress.items():
            store.set_progress(db, "funding", coin, next_t)
        db.commit()
    store.merge(here, tmp_path / "b.db")
    assert [t for (t,) in here.execute("SELECT t FROM funding ORDER BY t")] == [1, 2]
    assert [store.get_progress(here, "funding", c) for c in ("AAA", "BBB", "CCC")] == [50, 60, 7]
