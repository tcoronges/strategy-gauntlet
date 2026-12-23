# What a trade costs

Every simulated trade pays the venue's basic taker fee (0.045% per side) plus slippage, and every open
position pays or receives the real hourly funding.

Slippage is fitted to order books recorded by this project (`python -m gauntlet.engine.calibrate`, result in
`config/costs.toml`):

- **Spread**: half the gap between best bid and best ask. It shrinks as a coin's daily volume grows.
- **Impact**: how far the order walks into the book, by order size relative to daily volume.
- **Pessimism**: the fit uses the 75th percentile of what books charged, not the average.
- **Stress**: slippage is multiplied by up to 5 when the last bar's range was wider than normal for that
  coin, because spreads widen exactly when many strategies want to trade.
- **Size limit**: an order takes at most 5% of a bar's volume; the rest waits for the next bar.

Other rules: $10 minimum order, liquidation at the margin the venue asks for its riskiest coins, all
positions assumed to hit their worst price at the same moment, and 1% lost when a held coin is delisted.

**Known weakness.** Old order books cannot be bought back, so the model comes from recent hours only and the
stress multiplier is a judgement. That is why double costs is a mandatory test, and why the paper trader does
not use this model: it fills against real books, and the daily comparison shows whether the backtest was
too kind.
