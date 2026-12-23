"""Premium snapback: when a perp trades far from its oracle price, bet that the gap closes."""

PARAMS = {
    "entry_gap": 0.004,         # perp at least 0.40% away from the oracle, averaged over the last hour
    "largest_gap": 0.015,       # beyond 1.5% something is usually broken or being squeezed: stay out
    "exit_gap": 0.0008,         # gap closed
    "min_carry": 0.00005,       # funding must pay us at least 0.005% an hour to hold the position
    "stop_loss": 0.06,          # loss relative to BTC since entry
    "max_bars": 3,              # 12 hours
    "cooldown_bars": 3,
    "min_day_volume": 1000000.0,
    "max_day_volume": 80000000.0,
    "position_size": 0.2,
    "max_positions": 5,
}

SETTLEMENTS_PER_BAR = 4


def weights(panel, p):
    bars, coins = panel.shape
    out = np.zeros((bars, coins))
    if panel.btc < 0:
        return out
    side = np.zeros(coins)
    held = np.zeros(coins, dtype=int)
    entry = np.ones(coins)
    btc_entry = np.ones(coins)
    wait = np.zeros(coins, dtype=int)
    btc = panel.close[:, panel.btc]
    gap = np.nan_to_num(panel.premium)
    carry = np.nan_to_num(panel.funding) / SETTLEMENTS_PER_BAR
    for i in range(bars):
        wait = np.maximum(wait - 1, 0)
        for c in np.flatnonzero(side):
            held[c] += 1
            moved = panel.close[i, c] / entry[c] - btc[i] / btc_entry[c]
            closed = side[c] * gap[i, c] >= -p["exit_gap"]
            stopped = not np.isfinite(moved) or side[c] * moved <= -p["stop_loss"]
            if closed or stopped or held[c] >= p["max_bars"] or not panel.alive[i, c]:
                side[c] = 0
                wait[c] = p["cooldown_bars"]
        size = np.abs(gap[i])
        earns = np.sign(gap[i]) * carry[i]
        volume = panel.day_volume[i]
        wanted = (
            panel.alive[i]
            & (size >= p["entry_gap"])
            & (size <= p["largest_gap"])
            & (earns >= p["min_carry"])
            & (volume >= p["min_day_volume"])
            & (volume <= p["max_day_volume"])
            & (side == 0)
            & (wait == 0)
        )
        wanted[panel.btc] = False
        free = int(p["max_positions"]) - np.count_nonzero(side)
        if free > 0 and np.any(wanted):
            order = np.argsort(np.where(wanted, -size, 0.0), kind="stable")
            for c in order[: min(free, np.count_nonzero(wanted))]:
                side[c] = -np.sign(gap[i, c])
                held[c] = 0
                entry[c] = panel.close[i, c]
                btc_entry[c] = btc[i]
        out[i] = side * p["position_size"]
        out[i, panel.btc] = -np.sum(out[i])
    return out
