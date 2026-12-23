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

Failing any step ends it. A changed rule is a new strategy with a new name and an empty record.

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
- p-values come from a bootstrap that resamples whole weeks, on returns with BTC and S&P exposure removed.

## What the AI can and cannot do

Claude has no tools in the idea search: text goes in, text comes out. The code it writes runs in a separate
process that has no network, can write only to its own temporary folder, and cannot read the databases or
the log (Landlock on Linux, `sandbox-exec` on macOS). It is told the names, rules and verdicts of earlier
ideas, and never any number from the locked slice. Columns are shuffled, so code cannot name a coin.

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
