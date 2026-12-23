"""Stubborn crowd: follow the relative trend when the losing side still pays funding to stay in."""

PARAMS = {
    "trend_bars": 60,            # 10 days of price history
    "crowd_bars": 18,            # funding averaged over 3 days
    "min_trend": 1.0,            # relative move of one standard deviation
    "min_long_crowd": 0.00002,   # longs pay at least 0.002% an hour, above the usual baseline
    "min_short_crowd": 0.00001,  # shorts pay at least 0.001% an hour
    "stop_loss": 0.2,            # loss relative to BTC since entry
    "max_bars": 60,              # 10 days
    "cooldown_bars": 18,         # 3 days
    "min_day_volume": 1000000.0,
    "max_day_volume": 100000000.0,
    "position_size": 0.08,
    "max_per_side": 5,
    "max_imbalance": 2,          # new entries may not tilt the book further than this
}

SETTLEMENTS_PER_BAR = 4


def weights(panel, p):
    bars, coins = panel.shape
    out = np.zeros((bars, coins))
    if panel.btc < 0:
        return out
    n = int(round(p["trend_bars"]))
    m = int(round(p["crowd_bars"]))
    close = panel.close
    btc = close[:, panel.btc]
    logs = np.log(np.where(close > 0, close, np.nan))
    ret = np.full((bars, coins), np.nan)
    ret[1:] = logs[1:] - logs[:-1]
    funding = np.nan_to_num(panel.funding) / SETTLEMENTS_PER_BAR

    side = np.zeros(coins)
    held = np.zeros(coins, dtype=int)
    wait = np.zeros(coins, dtype=int)
    entry = np.ones(coins)
    btc_entry = np.ones(coins)

    for i in range(bars):
        wait = np.maximum(wait - 1, 0)
        ready = panel.hour[i] == 0 and i >= max(n, m)
        trend = np.zeros(coins)
        crowd = np.zeros(coins)
        usable = np.zeros(coins, dtype=bool)
        if ready:
            window = ret[i - n + 1 : i + 1]
            usable = panel.alive[i] & np.all(np.isfinite(window), axis=0)
            if np.any(usable):
                own = window[:, usable]
                market = np.median(own, axis=1)
                relative = own - market[:, None]
                noise = np.std(relative, axis=0) * math.sqrt(n)
                trend[usable] = np.sum(relative, axis=0) / np.maximum(noise, 1e-9)
            crowd = np.mean(funding[i - m + 1 : i + 1], axis=0)

        for c in np.flatnonzero(side):
            held[c] += 1
            moved = close[i, c] / entry[c] - btc[i] / btc_entry[c]
            stopped = not np.isfinite(moved) or side[c] * moved <= -p["stop_loss"]
            gave_up = ready and (side[c] * trend[c] <= 0 or side[c] * crowd[c] >= 0)
            if stopped or gave_up or held[c] >= p["max_bars"] or not panel.alive[i, c]:
                side[c] = 0
                wait[c] = int(round(p["cooldown_bars"]))

        if ready and np.isfinite(btc[i]):
            volume = panel.day_volume[i]
            allowed = (
                usable
                & (volume >= p["min_day_volume"])
                & (volume <= p["max_day_volume"])
                & (side == 0)
                & (wait == 0)
            )
            allowed[panel.btc] = False
            if panel.eth >= 0:
                allowed[panel.eth] = False
            go_short = allowed & (trend <= -p["min_trend"]) & (crowd >= p["min_long_crowd"])
            go_long = allowed & (trend >= p["min_trend"]) & (crowd <= -p["min_short_crowd"])
            wanted = go_short | go_long
            order = np.argsort(np.where(wanted, -np.abs(trend), 0.0), kind="stable")
            for c in order[: np.count_nonzero(wanted)]:
                s = 1 if go_long[c] else -1
                same = np.count_nonzero(side == s)
                other = np.count_nonzero(side == -s)
                if same + 1 > p["max_per_side"] or same + 1 - other > p["max_imbalance"]:
                    continue
                side[c] = s
                held[c] = 0
                entry[c] = close[i, c]
                btc_entry[c] = btc[i]

        out[i] = side * p["position_size"]
        out[i, panel.btc] = -np.sum(out[i])
    return out
