"""Record live market state that cannot be bought back later.

Every minute: oracle, mark, mid, premium, funding, open interest and volume for each coin.
Every ten minutes: a 20-level order book for each live coin.

Lines go to one JSONL file per hour, compressed when the hour ends:
    var/live/contexts/2026-12-23T04.jsonl.gz    {"t": ms, "dex": "", "coins": {coin: [values]}}
    var/live/books/2026-12-23T04.jsonl.gz       {"t": ms, "coin": ..., "time": ms, "bids": .., "asks": ..}
"""

import gzip
import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from gauntlet.config import LIVE_DIR, settings
from gauntlet.data.client import ApiError, Hyperliquid, single_instance
from gauntlet.report.status import beat

CONTEXT_FIELDS = (
    "oraclePx", "markPx", "midPx", "premium", "funding", "openInterest", "dayNtlVlm", "impactPxs",
)


def compact_contexts(universe: list[dict], contexts: list[dict]) -> dict:
    return {
        u["name"]: [c.get(f) for f in CONTEXT_FIELDS]
        for u, c in zip(universe, contexts, strict=True)
        if not u.get("isDelisted")
    }


class HourlyLog:
    """Append lines to the current hour's file and compress finished hours."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict) -> None:
        hour = datetime.fromtimestamp(record["t"] / 1000, UTC).strftime("%Y-%m-%dT%H")
        with open(self.folder / f"{hour}.jsonl", "a") as f:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
        self.compress_before(hour)

    def compress_before(self, hour: str) -> None:
        for path in self.folder.glob("*.jsonl"):
            if path.stem >= hour:
                continue
            partial = path.with_suffix(".partial")
            with open(path, "rb") as source, gzip.open(partial, "ab") as target:
                shutil.copyfileobj(source, target)
            partial.rename(path.with_suffix(".jsonl.gz"))
            path.unlink()


def record_contexts(api: Hyperliquid, log: HourlyLog) -> list[str]:
    """Write one snapshot of every market; returns the live coins of the main venue."""
    live: list[str] = []
    for dex in ["", *settings()["recorder"]["extra_dexes"]]:
        universe, contexts = api.contexts(dex)
        coins = compact_contexts(universe, contexts)
        log.write({"t": int(time.time() * 1000), "dex": dex, "coins": coins})
        if not dex:
            live = list(coins)
    return live


def record_book(api: Hyperliquid, log: HourlyLog, coin: str) -> None:
    book = api.book(coin)
    bids, asks = ([[level["px"], level["sz"]] for level in side] for side in book["levels"])
    now = int(time.time() * 1000)
    log.write({"t": now, "coin": coin, "time": book["time"], "bids": bids, "asks": asks})


def run() -> None:
    cfg = settings()["recorder"]
    api = Hyperliquid()
    contexts, books = HourlyLog(LIVE_DIR / "contexts"), HourlyLog(LIVE_DIR / "books")
    live: list[str] = []
    queue: list[str] = []
    next_context = next_books = 0.0
    while True:
        now = time.time()
        try:
            if now >= next_context:
                next_context = now + cfg["context_seconds"]
                live = record_contexts(api, contexts)
                beat("contexts", f"{len(live)} coins")
            elif now >= next_books and live and not queue:
                next_books = now + cfg["book_seconds"]
                queue = list(live)
            elif queue:
                record_book(api, books, queue.pop())
                if not queue:
                    beat("books", f"{len(live)} books")
            else:
                time.sleep(0.5)
        except (ApiError, OSError, ValueError, KeyError) as e:
            print(f"recorder: {type(e).__name__}: {e}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    with single_instance("recorder"):
        run()
