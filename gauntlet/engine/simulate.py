"""The one backtester. Every strategy goes through `simulate`.

Timing: weights[i] is decided at the close of bar i and filled during bar i+1, so a strategy can
never trade on a price it used to decide. Orders are sent only when a strategy changes a target;
positions otherwise drift. The whole bankroll is simulated, idle cash earns nothing.
"""

from dataclasses import dataclass, field

import numpy as np

from gauntlet.config import settings
from gauntlet.data.panel import Panel
from gauntlet.engine.costs import CostModel

MAX_BAR_PARTICIPATION = 0.05   # largest share of a bar's volume one order may take
MAINTENANCE_MARGIN = 1 / 6     # the venue's rule for its riskiest (3x) coins, applied to every coin
LIQUIDATION_PENALTY = 0.02
DELIST_PENALTY = 0.01
STRESS_WINDOW = 180            # bars used as the "normal" range of a coin


@dataclass
class Trade:
    coin: str
    start: int                 # bar index of the first fill
    end: int = -1
    side: int = 0
    notional: float = 0.0      # largest position value held
    pnl: float = 0.0           # dollars, after all costs
    costs: float = 0.0
    funding: float = 0.0


@dataclass
class Result:
    t_end: np.ndarray          # close time of each simulated bar, ms
    equity: np.ndarray         # bankroll at those times
    gross: np.ndarray          # position value / bankroll
    net: np.ndarray
    trades: list[Trade] = field(default_factory=list)
    costs: float = 0.0
    funding: float = 0.0
    liquidations: int = 0
    start_equity: float = 0.0
    closed_at_end: int = 0     # positions that were still open when the data ended
    closing_costs: float = 0.0


def stress(panel: Panel) -> np.ndarray:
    """How wide the last bar's range was compared with that coin's normal range."""
    width = (panel.high - panel.low) / panel.close
    out = np.ones(panel.shape)
    for i in range(1, len(width)):
        window = width[max(0, i - STRESS_WINDOW) : i]
        valid = np.isfinite(window).any(axis=0)
        normal = np.full(width.shape[1], np.nan)
        normal[valid] = np.nanmedian(window[:, valid], axis=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = width[i] / normal
        out[i] = np.where(np.isfinite(ratio), ratio, 1.0)
    return out


def clean_weights(weights: np.ndarray, panel: Panel) -> np.ndarray:
    """Apply the hard limits no strategy can exceed."""
    cfg = settings()["engine"]
    limited = np.where(np.isfinite(weights) & panel.alive, weights, 0.0)
    limited = np.clip(limited, -cfg["max_coin_weight"], cfg["max_coin_weight"])
    gross = np.abs(limited).sum(axis=1, keepdims=True)
    return limited * np.minimum(1.0, cfg["max_gross"] / np.maximum(gross, 1e-12))


def simulate(
    panel: Panel,
    weights: np.ndarray,
    costs: CostModel,
    first: int = 1,
    bankroll: float | None = None,
    late: bool = False,
    stress_ratio: np.ndarray | None = None,
) -> Result:
    """Trade `weights` from bar `first` to the end of the panel, then close everything.

    late=True fills at the average price of the bar after the decision instead of its open.
    """
    start_equity = equity = bankroll or settings()["engine"]["bankroll_usd"]
    min_order = settings()["costs"]["min_order_usd"]
    target = clean_weights(weights, panel)
    target[: first - 1] = 0.0
    n_bars, n_coins = panel.shape
    day_volume = panel.day_volume()
    stress_ratio = stress(panel) if stress_ratio is None else stress_ratio
    fill_prices = (panel.high + panel.low + panel.close) / 3 if late else panel.open

    units, mark = np.zeros(n_coins), np.full(n_coins, np.nan)
    goal, pending = np.zeros(n_coins), np.zeros(n_coins, dtype=bool)
    open_trades: dict[int, Trade] = {}
    out = Result(panel.t[first:] + (panel.t[1] - panel.t[0]), *(np.zeros(n_bars - first) for _ in range(3)))
    out.start_equity = start_equity

    def close_out(coin: int, bar: int) -> None:
        trade = open_trades.pop(coin)
        trade.end = bar
        out.trades.append(trade)

    def book(pnl: np.ndarray, coins: np.ndarray, kind: str = "") -> None:
        """Add dollar results to the account and to the trades they belong to."""
        nonlocal equity
        equity += pnl[coins].sum()
        for coin in coins:
            trade = open_trades[coin]
            trade.pnl += pnl[coin]
            if kind == "cost":
                trade.costs -= pnl[coin]
                out.costs -= pnl[coin]
            elif kind == "funding":
                trade.funding += pnl[coin]
                out.funding += pnl[coin]

    for i in range(first, n_bars):
        previous = target[i - 2] if i >= 2 else np.zeros(n_coins)
        changed = target[i - 1] != previous
        goal = np.where(changed, target[i - 1], goal)
        pending |= changed

        # 1. Coins whose data stops while we hold them: settle at the last mark, with a penalty.
        held = np.flatnonzero(units)
        gone = held[~np.isfinite(panel.close[i, held])]
        gone = gone[~np.isfinite(panel.close[i : i + 6, gone]).any(axis=0)]
        if len(gone):
            book(-np.abs(units * np.nan_to_num(mark)) * DELIST_PENALTY, gone, "cost")
            for coin in gone:
                units[coin] = 0.0
                close_out(coin, i)

        # 2. Existing positions move from the last mark to this bar's fill price, then orders fill.
        price = fill_prices[i]
        tradable = np.isfinite(price) & (np.nan_to_num(panel.volume[i]) > 0)
        held = np.flatnonzero((units != 0) & tradable)
        if len(held):
            book(units * (price - np.nan_to_num(mark)), held)
            mark[held] = price[held]
        for coin in np.flatnonzero(pending & tradable):
            wanted = goal[coin] * max(equity, 0.0) / price[coin]
            delta = wanted - units[coin]
            closing = goal[coin] == 0
            size = abs(delta) * price[coin]
            if (size < min_order and not closing) or delta == 0:
                pending[coin] = False
                continue
            allowed = MAX_BAR_PARTICIPATION * panel.volume[i, coin]
            if size > allowed:
                delta *= allowed / size
                size = allowed
            else:
                pending[coin] = False
            before = units[coin]
            crossing = before != 0 and np.sign(before + delta) not in (0, np.sign(before))
            cost = size * costs.rate(size, day_volume[i - 1, coin], stress_ratio[i - 1, coin])
            if before == 0 or crossing:
                if crossing:
                    close_share = abs(before) / abs(delta)
                    open_trades[coin].pnl -= cost * close_share
                    open_trades[coin].costs += cost * close_share
                    equity -= cost * close_share
                    out.costs += cost * close_share
                    cost *= 1 - close_share
                    close_out(coin, i)
                open_trades[coin] = Trade(panel.coins[coin], i, side=int(np.sign(delta)))
            units[coin] = 0.0 if closing and not pending[coin] else before + delta
            mark[coin] = price[coin]
            trade = open_trades[coin]
            trade.pnl -= cost
            trade.costs += cost
            trade.notional = max(trade.notional, abs(units[coin]) * price[coin])
            equity -= cost
            out.costs += cost
            if units[coin] == 0:
                close_out(coin, i)

        # 3. Inside the bar, assume every position hits its worst price at the same moment.
        held = np.flatnonzero(units)
        live = held[np.isfinite(panel.close[i, held])]
        if len(live):
            worst_price = np.where(units > 0, panel.low[i], panel.high[i])
            worst = np.nan_to_num(units * (worst_price - mark))
            exposure = np.abs(units[live] * worst_price[live]).sum()
            if equity + worst[live].sum() <= MAINTENANCE_MARGIN * exposure:
                penalty = np.nan_to_num(np.abs(units * worst_price)) * LIQUIDATION_PENALTY
                book(worst, live)
                book(-penalty, live, "cost")
                for coin in held:
                    units[coin] = 0.0
                    close_out(coin, i)
                pending[:] = False
                equity = max(equity, 0.0)
                out.liquidations += 1
                live = held = np.array([], dtype=int)

        # 4. Mark to the close and pay funding.
        if len(live):
            book(units * (panel.close[i] - mark), live)
            mark[live] = panel.close[i, live]
            book(-units * np.nan_to_num(panel.close[i] * panel.funding[i]), live, "funding")
        value = units[held] * np.nan_to_num(mark[held])
        k = i - first
        out.equity[k] = equity
        out.gross[k] = np.abs(value).sum() / max(equity, 1e-9)
        out.net[k] = value.sum() / max(equity, 1e-9)

    held = np.flatnonzero(units)
    if len(held):
        size = np.abs(units * np.nan_to_num(mark))
        out.closed_at_end, before_closing = len(held), out.costs
        book(-size * costs.rate(size, day_volume[-1], stress_ratio[-1]), held, "cost")
        out.closing_costs = out.costs - before_closing
        for coin in held:
            close_out(coin, n_bars - 1)
        out.equity[-1] = equity
    return out
