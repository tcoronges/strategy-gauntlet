"""One-off import of older hourly funding from a public archive, to avoid days of API calls.

Source: https://huggingface.co/datasets/ironflow/hyperliquid-funding (CC BY-NC 4.0, not redistributed
here). Every import is checked against a random sample from Hyperliquid's own API before it is kept.

    pip install -e '.[archive]'
    python -m gauntlet.data.import_archive FOLDER_WITH_PARQUET_FILES
"""

import random
import sys
from datetime import UTC
from pathlib import Path

from gauntlet.config import HOUR_MS, day_ms, settings
from gauntlet.data import store
from gauntlet.data.client import Hyperliquid

SAMPLES = 12
TOLERANCE = 1e-9


def read_folder(folder: Path) -> dict[str, list[tuple]]:
    import pyarrow.parquet as parquet

    start = day_ms(settings()["data"]["history_start"])
    out: dict[str, list[tuple]] = {}
    for path in sorted(folder.glob("*.parquet")):
        table = parquet.read_table(path, columns=["timestamp", "coin", "dex", "funding_rate", "premium"])
        columns = (table.column(name).to_pylist() for name in table.column_names)
        for stamp, coin, dex, rate, premium in zip(*columns, strict=True):
            if dex or rate is None or premium is None:
                continue
            t = round(stamp.replace(tzinfo=UTC).timestamp() * 1000 / HOUR_MS) * HOUR_MS
            if t >= start:
                out.setdefault(coin, []).append((coin, t, rate, premium))
    return out


def verify(rows: dict[str, list[tuple]], api: Hyperliquid) -> None:
    rng = random.Random(4)
    for coin in rng.sample(sorted(rows), SAMPLES):
        archived = {t: (rate, premium) for _, t, rate, premium in rows[coin]}
        start = rng.choice(sorted(archived))
        official = api.funding(coin, start - HOUR_MS // 2, start + 499 * HOUR_MS)
        compared = missing = 0
        for r in official:
            t = round(r["time"] / HOUR_MS) * HOUR_MS
            if t > max(archived):
                continue
            if t not in archived:
                missing += 1
                continue
            rate, premium = archived[t]
            wrong = max(abs(rate - float(r["fundingRate"])), abs(premium - float(r["premium"])))
            if wrong > TOLERANCE:
                raise SystemExit(f"{coin} differs from the API at {t}")
            compared += 1
        print(f"{coin}: {compared} hours identical to the API, {missing} missing", flush=True)


def run(folder: Path) -> None:
    rows = read_folder(folder)
    verify(rows, Hyperliquid())
    db = store.connect()
    for coin, records in rows.items():
        db.executemany("INSERT OR IGNORE INTO funding VALUES(?,?,?,?)", records)
        last = max(r[1] for r in records)
        if last > (store.get_progress(db, "funding", coin) or 0):
            store.set_progress(db, "funding", coin, last + 1)
    db.commit()
    print(f"imported {sum(map(len, rows.values()))} hours for {len(rows)} coins")


if __name__ == "__main__":
    run(Path(sys.argv[1]))
