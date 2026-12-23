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
])
def test_editing_or_deleting_an_entry_is_detected(damage):
    for x in (1, 2, 3):
        ledger.append("note", x=x)
    path = ledger.config.LEDGER
    path.write_text("\n".join(damage(path.read_text().splitlines())) + "\n")
    with pytest.raises(ledger.Tampered):
        ledger.read()
