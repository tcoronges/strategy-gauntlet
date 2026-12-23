# Premium snapback

**Idea.** A perp's price should stay near its oracle price (the average spot price on other
exchanges). When it drifts far away, bet that it comes back, and hedge the market with BTC.

**Who is on the losing side, and why they will keep losing.** Traders in a hurry to get into a small
coin with leverage. They push the perp above (or below) the real price and pay funding every hour for
the privilege. Larger firms could close the gap, but on coins trading a few million dollars a day the
profit is too small to be worth their capital and risk.

**Rules, checked every 4 hours at the bar close**

- Enter when the last hour's average premium is between 0.40% and 1.50% either way, funding pays us at
  least 0.005% an hour, and the coin traded between $1m and $80m in the last 24 hours.
- Short the coin if the perp is above the oracle, long if it is below. 20% of the bankroll each, at
  most 5 at once, largest gap first. An equal and opposite BTC position hedges the total.
- Exit when the gap is under 0.08%, after 12 hours, or at a 6% loss relative to BTC.
- Then leave that coin alone for 12 hours.

**Where the numbers come from.** They are the rules of the earlier paper test ("running rules" in the
December 2026 archive), carried over unchanged. The one difference is that decisions are made every 4 hours
instead of every hour, because hourly prices only go back 7 months and 4-hour prices go back over two years.

**What was already seen.** 24 August to 21 December 2026, on 48 coins chosen by their December volume.
That period is part of development history and is not evidence.
