# How it works, in more detail

## The life of an idea

| Step | What happens | Where |
|---|---|---|
| 1. Idea | Claude proposes rules, says who loses the money, and writes one file of code | `research/pipeline.py` |
| 2. Allowed? | The code is checked against an allow-list and must run on made-up prices | `engine/sandbox.py` |
| 3. Logged | The attempt is written to the trial log before it runs, so a crash still counts | `research/judge.py` |
| 4. Honest? | It is re-run on shortened history; any changed decision means it saw the future | `engine/causality.py` |
| 5. Development test | Whole bankroll, all costs, against the S&P 500 with dividends on the same dates | `engine/`, `research/gates.py` |
| 6. Attacks | No best coin, no best trades, late entry, double costs, other quarters, moved parameters, more money | `research/attacks.py` |
| 7. Critic | A fresh Claude session argues that the result is fake. It can reject, never approve | `research/pipeline.py` |
| 8. Locked slice | One look at eight months nobody tuned on. The bar rises with every look | `research/judge.py` |
| 9. Paper trading | Frozen rules on live order books, with kill rules that stop it | `paper/` |
| 10. Final label | "Ready for a small real-money test" needs months of paper results that pass too | `paper/forward.py` |

Failing any step ends it. A changed rule is a new strategy with a new name and an empty record. The same
rules under another name are recognised and refused, and a near copy (daily returns more than 95% correlated)
of an idea that already met the critic or the locked slice is rejected.

## Three kinds of history

- **Development**: 11 September 2024 to 31 December 2025, and 23 August to 21 December 2026. Ideas may be
  tried here. The later part was already seen by earlier work, so it can never count as proof.
- **Locked**: 1 January to 22 August 2026. `cli seal` moves these rows out of the market database into a
  separate read-only file. Triggers in the market database drop any locked row that a download tries to
  put back, and every test refuses to start if it finds one. Only the judge opens the file, once per idea,
  after writing the look in the log.
- **Forward**: everything after 22 December 2026, met only by paper trading.

## Timing

Prices are 4-hour bars. A decision made at the close of a bar is filled at the open of the next one; the
"late entry" attack fills at that bar's average price instead. In live trading it takes several minutes
after the close to download every market within the rate limit, so real decisions fall between the two.

## Counting attempts

Trying many ideas guarantees that one looks good by luck. So:

- Every attempt is counted, including the ones made before this project.
- The development test uses the deflated Sharpe ratio (Bailey and López de Prado): the result must beat
  what the best of that many skill-less ideas would show.
- The k-th look at the locked slice must reach p ≤ 0.10 / (k(k+1)). Over any number of looks, the chance of
  one false pass stays under 10%.
- p-values come from a bootstrap that resamples whole weeks, on returns with the exposure to BTC, the S&P 500
  and an equal-weight altcoin index removed. A book that is short small coins and long BTC is a market bet,
  not skill.
- Every significance test adds one more day as bad as the worst day seen. Without it, a strategy with no edge
  that wins 1% often and loses 6% rarely passes a 1.7% test about 4% to 8% of the time; with it, 2% to 3%.
- The forward test is judged once, on a day fixed when the account opens. Judging every day until it passes
  would give a strategy with no edge about a 20% chance instead of 5%.

## What the tests can and cannot see

Measured on simulated strategies (20% yearly volatility, fat tails). A true Sharpe ratio of 1 is good, 2 is rare.

| True Sharpe | Passes the development test as attempt 15 | Passes the first locked look | Passes a year of paper trading | Passes all three |
|---|---|---|---|---|
| 0 | 0.1% | 4% | 3% | about 0% |
| 1 | 2% | 14% | 20% | 0.1% |
| 2 | 22% | 37% | 54% | 4.5% |
| 3 | 67% | 65% | 86% | 39% |

The attacks and the kill rules lower these chances further. So "nothing passed" means that nothing far better
than the market was found. A modest real edge would usually be rejected too. That is the price of rarely being
fooled with eight months of locked history.

Wild strategies are punished twice. With a true Sharpe ratio of 2, the 20% drawdown limit is met 87%, 52% and
19% of the time at a yearly volatility of 20%, 30% and 40%, and the kill rules stop 5%, 22% and 53% within a year.

**Rare disasters are the weak spot.** The promise of "under 10% false passes" holds for ordinary returns. A
strategy with no edge that loses about 20% on one day in 200 passes the locked test about 30% of the time when
no such day falls in it. The development test (about 5%) and a year of paper trading (16%) also have to be
passed, which leaves about 0.2% for the whole path.

No test on returns can see a disaster that has not happened yet. A strategy that quietly risks a crash once
every few years can pass everything here. That is one reason for the kill rules, and for starting small.

## Kill rules

A paper account is stopped for good at a 25% fall from its peak, a 10% loss in a day, or trades far worse
than the backtest (all of them together, or the latest 40). A strategy that behaves exactly like its backtest
has about a 7% chance of being stopped by mistake within 100 trades, and 16% within 400. One whose edge is
gone is stopped within 100 trades about half of the time, and within 400 trades about 90% of the time.
Both numbers depend on the strategy. If the average trade is small next to the spread of results (0.4% against
4%), a lost edge is noticed only about 25% of the time by 100 trades and 55% by 400, and across the shapes tried
the false stops by 400 trades ranged from 1% to 45%.

## What the AI can and cannot do

Claude has no tools in the idea search: text goes in, text comes out. The code it writes runs in a separate
process that has no network, can write only to its own temporary folder, and cannot read the databases or
the log (Landlock on Linux, `sandbox-exec` on macOS). It is told the names, rules and verdicts of earlier
ideas, and never any number from the locked slice. Columns are shuffled, so code cannot name a coin.

The machine shares a Claude subscription with its owner. It reads how full the 5-hour and weekly limits are
before each question, counts only the rise since its own run began, and stops at 20% of either
([`research/usage.py`](../gauntlet/research/usage.py)). If it cannot read them, it uses no AI.

The trial log is a chain: each entry holds the hash of the one before. A daily copy goes to the `records`
branch on GitHub, and the backup refuses to run if the log no longer starts with the copy it made before.

## What independent reviewers broke

Separate reviewers who had not written the code attacked it before the first strategy was judged. What they
found, all fixed and covered by tests:

- Python's `match` statement could reach forbidden attributes and write files. The allow-list now covers
  syntax as well as names, and the operating system enforces the walls.
- Locking away the S&P 500 data gave the next period a false jump of several percent.
- The look-ahead check skipped the first 90 days of each period and could miss a peek at one hour a week.
- A download running during sealing could put locked rows back, and count their funding twice.
- The liquidation rule was softer than the venue's for the riskiest coins.
- Code could pick columns by number, which is picking known winners by name.
- The forward test was checked daily and could pass on any lucky day.
- "Without the best coin" removed the coin but kept its hedge, and could mistake the hedge for the best coin.
- Settings that did nothing counted as proof of robustness, and constants outside the settings were never moved.
- A comment or a new name bought a rejected idea a second try, and two judges at once could share one look.
- The end of the log could be cut off unnoticed, and a damaged log stopped the kill rules from working.
- From the 20th locked look on, the p-value could not get small enough for anything to pass.
- One coin without an order book, or one crashing strategy, kept a killed account from closing its positions.
- Days on which the machine was off counted as days of paper trading.
- A lost paper database, a frozen price feed or decisions that were always late left the dashboard green.
- Lost records would have replaced their own backup, and a crash could leave the backup stuck.
- A bar or funding rate that the venue published late was skipped for ever.
- A malformed idea ended the whole weekly search, and an idea cut off between two steps was forgotten.

A second round attacked the fixes and found more, also fixed before the first strategy was judged:

- Slow answers from the venue, or one strategy that hangs, could hold up the kill rules for minutes.
- An account killed while its forward test was being computed could still get the final label.
- A choice could be hidden in a sum of allowed numbers or inside a piece of text.
- A BTC/ETH pair counted as a hedge, so the attack that removes the best coin did not touch it.
- An honest strategy with few settings could never pass, because four nearby settings were required. The
  minimum is now two. This is the only pass rule changed after it was first written, and it was changed before
  any strategy had been tested.
- An idea tested under older rules could wait for its locked look for ever.
- A failed publication or a stuck idea kept the weekly job red or blocked after the cause was gone.
- One coin that could not be downloaded stopped the update of all the others.

A third round, on the fixes of the second:

- A funding record that arrived late made a healthy position look untradable, so it was sold.
- A killed account could buy back a coin that had been delisted while it held it.
- Weights on coins that cannot be traded could disguise the best coin as a hedge.
- Changing only the size of every position counted as proof of robustness.
- Text could still be turned into hidden numbers, for example `len("abcdefg")`.
- A failing extra market kept order books from being recorded, and a search in which nothing could be tested
  looked like a success.

A fourth round, on 30 December 2026, after a week of running. No verdict changed:

- Code could read `PARAMS` directly, or set it twice, and the test that moves every setting missed those numbers.
- A nearby setting that stopped the strategy from trading was dropped as a change of size, not counted as a failure.
- A bankroll below zero could show up as a huge gain in the tests with late entry or double costs.
- An empty `ledger.head`, as a power cut can leave behind, turned off the check for a shortened log.
- An idea still in review counted as a failure and could pause the search before it was finished.
- A frozen price feed was logged as new equity, so a dead day counted as a watched one.
- The forward test compared trades from before its first midnight with returns from after it.
- A coin delisted shortly before the daily download could lose its last bar.
- Any commit, even to a test, turned the machine red until it was installed. Now only code that it runs does.
- An account on paid extra usage raised an alarm instead of skipping the search, and the weekly report could
  show last Sunday's ideas twice.

A review of those fixes found more, now also fixed:

- A size of 1 moved down to 0 counted as a losing setting, although it is only a change of size.
- Text given to a named argument could still be turned into a hidden number. Only a few numpy words are allowed now.
- While prices were down or frozen, equity was written over the last known moment, perhaps over yesterday's.
- An interrupted idea could bring the search to its pause, and it still asked for new ideas.
- A delisted coin is now asked for during two weeks, so a failed download or two loses nothing.
- The weekly report now starts where the last one ended, so no idea is missing or shown twice.

One gap is known and left open: code can still build a number out of other numbers through variables, where the
test that moves every setting does not see it. The critic is told to look for that.
