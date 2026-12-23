# Pipeline canary

**This is not a trading idea and will never be judged as one.** It has no edge and should slowly lose its
trading costs. It exists so that the paper trader is always exercised on live data: if the canary's fills,
funding or comparison with the backtest look wrong, the results of real strategies cannot be trusted either.

Rules: every 4 hours, take the 12 busiest coins. Hold 5% of the bankroll long in one and 5% short in
another, and move to the next pair every 8 hours.
