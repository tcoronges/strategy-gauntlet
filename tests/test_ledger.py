import numpy as np
import pytest

from gauntlet.research import ledger


def test_chain_accepts_appends_and_counts_attempts():
    ledger.append("earlier_work", attempts=5)
    for trial in ("a", "b", "b"):
        ledger.append("trial", trial=trial)
    assert ledger.attempts() == 7
    assert [e["n"] for e in ledger.read()] == [1, 2, 3, 4]


@pytest.mark.parametrize("damage", [
    lambda lines: [lines[0].replace('"x": 1', '"x": 2'), *lines[1:]],
    lambda lines: lines[1:],
    lambda lines: [lines[0], lines[2]],
    lambda lines: lines[:2],
    lambda lines: [*lines[:2], lines[2][:20]],
])
def test_editing_or_deleting_an_entry_is_detected(damage):
    for x in (1, 2, 3):
        ledger.append("note", x=x)
    path = ledger.config.LEDGER
    path.write_text("\n".join(damage(path.read_text().splitlines())) + "\n")
    with pytest.raises(ledger.Tampered):
        ledger.read()


def test_a_write_cut_short_by_a_crash_is_dropped_and_the_log_goes_on():
    ledger.append("note", x=1)
    with open(ledger.config.LEDGER, "a") as f:
        f.write('{"half": ')
    assert len(ledger.read()) == 1
    ledger.append("note", x=np.float64(2), ok=np.bool_(True))
    assert [e.get("x") for e in ledger.read()] == [1, 2]


def test_a_missing_head_is_only_accepted_right_after_the_first_entry():
    head = ledger.config.LEDGER.with_suffix(".head")
    ledger.append("note", x=1)
    head.unlink()
    assert len(ledger.read()) == 1
    ledger.append("note", x=2)
    head.unlink()
    with pytest.raises(ledger.Tampered):
        ledger.read()


@pytest.mark.parametrize("content", ["", "3", "x y", "0 abc"])
def test_a_damaged_head_is_never_taken_for_a_complete_log(content):
    for x in (1, 2, 3):
        ledger.append("note", x=x)
    ledger.config.LEDGER.with_suffix(".head").write_text(content)
    with pytest.raises(ledger.Tampered, match="damaged"):
        ledger.read()
