# Stubborn crowd: trade against leveraged traders who are losing and still paying funding

**Idea.** Short small coins that have fallen against the market for ten days while longs still pay unusually high funding, and buy small coins that have risen while shorts still pay to hold. The position follows the relative trend, collects funding, and lasts for days until the crowd gives up. The code has not been run or backtested, so its performance is unknown.

**Who is on the losing side, and why they will keep losing.** The losers are leveraged retail traders who average down on a falling small coin, or keep shorting a rising one because it 'has gone too far'. They hold losing positions because closing makes the loss real, and they pay funding every hour while they wait. Their eventual stop-outs and liquidations push the price further in our direction. New traders and new coins keep replacing those who are wiped out. Larger firms can see the same pattern, but these coins trade too little for a multi-day position worth their time, and the trade carries squeeze risk that cannot be arbitraged away. The main risk to this argument is that negative funding sometimes reflects informed hedgers or spot holders, who are not losing overall. That is why the rule also requires the price to be moving against the paying side.

**Rules, checked every 4 hours at the bar close**

**Universe.** Coins other than BTC and ETH that are tradable, have a full 10-day price history, and traded $1m to $100m in the last 24 hours.

**Signals, computed once a day at the 00:00 UTC close**
- Relative trend: the coin's 10-day log return minus that of the median coin, divided by the volatility of that relative return over the same 10 days.
- Crowd: average hourly funding over the last 3 days.

**Entry**
- Short when relative trend is at or below -1 and longs pay at least 0.002% an hour. This is above Hyperliquid's usual 0.00125% baseline.
- Long when relative trend is at or above +1 and shorts pay at least 0.001% an hour.
- Strongest trends come first, with at most 5 longs and 5 shorts.
- A new position may not make one side exceed the other by more than 2 positions. Exits can leave a larger imbalance temporarily.

**Exit, whichever comes first**
- At the daily check, the relative trend has crossed zero, or 3-day average funding is no longer paid by the other side.
- At any bar, the position has lost 20% relative to BTC.
- The position has been held for 10 days.
- The coin is no longer tradable.
- After any exit, the coin is skipped for 3 days.

**Sizing.** Each position is a fixed 8% of the bankroll, or $24 on $300. Targets are not adjusted while a position is open.

**Hedge.** BTC offsets the net dollar value of the coin positions and changes only when a position opens or closes. The long/short balance limit is there to restrain remaining altcoin exposure.

**What would disprove it.** The idea is wrong if results come only from funding received while price moves lose money, or if the same trend rule without the funding condition does equally well.

*Proposed by the automated idea search on 2026-12-23.*
