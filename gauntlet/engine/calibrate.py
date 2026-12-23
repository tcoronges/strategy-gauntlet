"""Fit the slippage model to recorded order books and write config/costs.toml.

Uses the 75th percentile of what books charged rather than the average, so the backtest should
overstate costs more often than it understates them. Re-running this changes the engine version.
"""

import gzip
import json
from pathlib import Path

import numpy as np

from gauntlet.config import LIVE_DIR, REPO
from gauntlet.data.recorder import CONTEXT_FIELDS

SIZES = (100, 1_000, 10_000, 100_000)
PESSIMISM = 0.75
FLOOR_BPS = 0.5


def read_lines(folder: Path):
    for path in sorted(folder.glob("*.jsonl*")):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt") as f:
            for line in f:
                yield json.loads(line)


def day_volumes() -> dict[str, float]:
    column = CONTEXT_FIELDS.index("dayNtlVlm")
    latest: dict[str, float] = {}
    for record in read_lines(LIVE_DIR / "contexts"):
        if record["dex"] == "":
            latest.update({c: float(v[column]) for c, v in record["coins"].items()})
    return latest


def walk(levels: list, notional: float) -> float | None:
    """Average price paid for `notional` dollars, or None if the book is too thin."""
    left, units = notional, 0.0
    for price, size in levels:
        price, size = float(price), float(size)
        take = min(left, price * size)
        units += take / price
        left -= take
        if left <= 1e-9:
            return notional / units
    return None


def fit(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Power law y = scale * x^power, with the scale raised to the pessimistic quantile."""
    power, intercept = np.polyfit(np.log(x), np.log(y), 1)
    residual = np.log(y) - (power * np.log(x) + intercept)
    return float(np.exp(intercept + np.quantile(residual, PESSIMISM))), float(power)


def run() -> dict:
    volumes = day_volumes()
    spreads, impacts = [], []
    books = 0
    for book in read_lines(LIVE_DIR / "books"):
        volume = volumes.get(book["coin"], 0.0)
        if not book["bids"] or not book["asks"] or volume < 10_000:
            continue
        books += 1
        bid, ask = float(book["bids"][0][0]), float(book["asks"][0][0])
        mid = (bid + ask) / 2
        half = (ask - bid) / 2 / mid * 1e4
        spreads.append((volume, max(half, FLOOR_BPS / 10)))
        for size in SIZES:
            for levels, sign in ((book["asks"], 1), (book["bids"], -1)):
                paid = walk(levels, size)
                if paid:
                    extra = sign * (paid - mid) / mid * 1e4 - half
                    if extra > 0.01:
                        impacts.append((size / (0.01 * volume), extra))
    spread, impact = np.array(spreads), np.array(impacts)
    spread_scale, spread_power = fit(spread[:, 0] / 1e6, spread[:, 1])
    impact_scale, impact_power = fit(impact[:, 0], impact[:, 1])
    fitted = {
        "spread_at_1m": round(spread_scale, 3), "spread_power": round(-spread_power, 3),
        "impact_scale": round(impact_scale, 3), "impact_power": round(impact_power, 3),
        "floor_bps": FLOOR_BPS,
    }
    lines = [f"# Written by gauntlet.engine.calibrate from {books} recorded order books.", "[slippage]"]
    lines += [f"{k} = {v}" for k, v in fitted.items()]
    (REPO / "config" / "costs.toml").write_text("\n".join(lines) + "\n")
    return fitted


if __name__ == "__main__":
    print(run())
