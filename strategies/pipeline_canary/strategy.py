"""Not a strategy. Trades a little at every bar to prove that the paper trader works."""

PARAMS = {"position_size": 0.05, "holding_bars": 2, "markets": 12}


def weights(panel, p):
    """Long one coin and short another, taking turns through the 12 busiest markets."""
    bars, coins = panel.shape
    out = np.zeros((bars, coins))
    count = int(p["markets"])
    for i in range(bars):
        busiest = np.argsort(-np.where(panel.alive[i], panel.day_volume[i], 0.0), kind="stable")[:count]
        if panel.day_volume[i, busiest[-1]] <= 0:
            continue
        turn = int(panel.weekday[i] * 6 + panel.hour[i] // 4) // int(p["holding_bars"])
        out[i, busiest[turn % count]] = p["position_size"]
        out[i, busiest[(turn + count // 2) % count]] = -p["position_size"]
    return out
