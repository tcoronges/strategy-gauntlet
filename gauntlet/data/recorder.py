"""Record live market state that cannot be bought back later.

Every minute: oracle, mark, mid, premium, funding, open interest and volume for each coin.
Every ten minutes: a 20-level order book for each live coin.

Lines go to one JSONL file per hour, compressed when the hour ends:
    var/live/contexts/2026-12-23T04.jsonl.gz    {"t": ms, "dex": "", "coins": {coin: [values]}}
    var/live/books/2026-12-23T04.jsonl.gz       {"t": ms, "coin": ..., "time": ms, "bids": .., "asks": ..}
"""

import contextlib
import gzip
import json
import os
import time
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from gauntlet.config import LIVE_DIR, settings
from gauntlet.data.client import Hyperliquid, single_instance
from gauntlet.report.status import beat

CONTEXT_FIELDS = (
    "oraclePx", "markPx", "midPx", "premium", "funding", "openInterest", "dayNtlVlm", "impactPxs",
)
MIN_SHARE = 0.5            # below this share of good answers the feed counts as broken
MAX_BOOK_AGE_MS = 60_000
DAMAGE = (OSError, EOFError, zlib.error)  # what a broken archive raises


def compact_contexts(universe: list[dict], contexts: list[dict]) -> dict:
    return {
        u["name"]: [c.get(f) for f in CONTEXT_FIELDS]
        for u, c in zip(universe, contexts, strict=True)
        if not u.get("isDelisted")
    }


class HourlyLog:
    """Append lines to the current hour's file and compress finished hours."""

    def __init__(self, folder: Path):
        self.folder, self.torn = folder, False
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.glob("*.jsonl"):  # a crash can leave half a line; keep it apart from the next
            if not path.read_bytes().endswith(b"\n"):
                with open(path, "a") as f:
                    f.write("\n")

    def write(self, record: dict) -> None:
        hour = datetime.fromtimestamp(record["t"] / 1000, UTC).strftime("%Y-%m-%dT%H")
        line = json.dumps(record, separators=(",", ":")) + "\n"
        start, self.torn = "\n" if self.torn else "", True  # a full disk can cut a line short
        with open(self.folder / f"{hour}.jsonl", "a") as f:
            f.write(start + line)
        self.torn = False
        for path in self.folder.glob("*.jsonl"):
            if path.stem < hour:
                try:
                    compress(path)
                except OSError as e:  # the lines are safe in the plain file; try again next time
                    print(f"could not compress {path.name}: {e}", flush=True)


def compress(path: Path) -> None:
    """Replace a finished file by a compressed copy, which is checked before the original goes."""
    target, partial = path.with_suffix(".jsonl.gz"), path.with_suffix(".partial")
    # If the clock was set back, this hour already has a compressed file: keep it and add to it.
    lines, before = path.read_bytes(), b""
    if target.exists():
        try:
            before = gzip.decompress(target.read_bytes())
        except DAMAGE:
            target.rename(path.with_suffix(".damaged"))
    # After a crash between the last two steps below, the compressed file already has these lines.
    text = before if before.endswith(lines) else before + lines
    with open(partial, "wb") as f:
        f.write(gzip.compress(text))
        f.flush()
        os.fsync(f.fileno())
    if gzip.decompress(partial.read_bytes()) != text:
        raise OSError(f"{partial.name} does not match its source")
    partial.rename(target)
    path.unlink()


def read_lines(folder: Path) -> Iterator[dict]:
    """Every record in a folder, oldest file first, without lines that were cut short."""
    for path in sorted(folder.glob("*.jsonl*")):
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rt") as f:
                for line in f:
                    with contextlib.suppress(json.JSONDecodeError):
                        yield json.loads(line)
        except DAMAGE as e:
            print(f"{path.name} is damaged: {e}", flush=True)


def record_contexts(api: Hyperliquid, log: HourlyLog) -> dict[str, list]:
    """Write one snapshot of every market; returns the coins of the main venue."""
    def record(dex: str, retries: int | None = None) -> dict[str, list]:
        coins = compact_contexts(*api.contexts(dex, retries))
        log.write({"t": int(time.time() * 1000), "dex": dex, "coins": coins})
        return coins

    main = record("")
    for dex in settings()["recorder"]["extra_dexes"]:
        try:
            record(dex, retries=1)
        except Exception as e:  # an extra must not keep the main venue from being recorded
            print(f"recorder: no contexts for {dex}: {e}", flush=True)
    return main


def record_book(api: Hyperliquid, log: HourlyLog, coin: str) -> bool:
    """Write one order book. Returns whether it was fresh and had two sides."""
    book = api.book(coin)
    bids, asks = ([[level["px"], level["sz"]] for level in side] for side in book["levels"])
    now = int(time.time() * 1000)
    log.write({"t": now, "coin": coin, "time": book["time"], "bids": bids, "asks": asks})
    return bool(bids and asks) and abs(now - book["time"]) < MAX_BOOK_AGE_MS


def report_contexts(coins: dict[str, list], before: dict[str, list]) -> None:
    """A feed that answers but never changes is as dead as one that does not answer."""
    moving = sum(coins[c] != before.get(c) for c in coins)
    beat("contexts", f"{len(coins)} coins, {moving} changed", ok=moving >= MIN_SHARE * max(len(coins), 1))


def run() -> None:
    cfg = settings()["recorder"]
    api = Hyperliquid()
    contexts, books = HourlyLog(LIVE_DIR / "contexts"), HourlyLog(LIVE_DIR / "books")
    live: dict[str, list] = {}
    queue: list[str] = []
    asked = fresh = 0
    next_context = next_books = 0.0
    while True:
        now = time.monotonic()  # the wall clock can jump
        try:
            if now >= next_context:
                next_context = now + cfg["context_seconds"]
                before, live = live, record_contexts(api, contexts)
                report_contexts(live, before)
            elif queue:
                fresh += record_book(api, books, queue.pop())
            elif asked:
                beat("books", f"{fresh} of {asked} books fresh", ok=fresh >= MIN_SHARE * asked)
                asked = 0
            elif now >= next_books and live:
                next_books = now + cfg["book_seconds"]
                queue, asked, fresh = list(live), len(live), 0
            else:
                time.sleep(0.5)
        except Exception as e:  # one bad answer must not stop the recording of everything else
            print(f"recorder: {type(e).__name__}: {e}", flush=True)
            time.sleep(1)


if __name__ == "__main__":
    with single_instance("recorder"):
        run()
