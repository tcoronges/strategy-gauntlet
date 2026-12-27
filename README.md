# Strategy Gauntlet

A machine that looks for small trading edges, tries hard to prove each one wrong, and paper trades whatever
is left. It runs unattended on a small home server. No real money is involved anywhere.

The aim is a strategy that beats the S&P 500 (dividends included) after every cost, on the whole bankroll,
without being a hidden bet on crypto or stocks going up. The rule that shapes everything else: **"nothing
passed" is a fine answer, a weak strategy dressed up as a winner is not.**

## Results so far

**Nothing has passed.** Two ideas have been judged and both were rejected. No strategy is being paper traded.

| Idea | Verdict | Why |
|---|---|---|
| [Premium snapback](strategies/premium_snapback/RULES.md): bet that a perp far from its spot price returns | Rejected on development history, 23 December 2026 | Made 5.7% in 596 days while the S&P 500 made 20.5%, with a worst drawdown of 49% (limit 20%). Loses 29% without its best coin and 35% at double cost |
| [Stubborn crowd](strategies/stubborn_crowd/RULES.md): trade against losing traders who keep paying funding. Written by the weekly idea search in its trial run | Rejected on development history, 23 December 2026 | Lost 38% in 596 days, and no quarter was positive |

The premium snapback came from an earlier test that looked good: 55 trades in 120 days at about +2.5% each.
That test used 48 coins picked by their trading volume at the end of the period. Here, with every coin that was
listed at the time, the same 120 days lose 27%. Other things differ too (decisions every 4 hours, fitted
costs), but the lesson stands: a short test on hand-picked coins proved nothing.

Fourteen attempts made before this project (variants of the premium snapback, weather markets, funding spreads,
listing trades and others) count in the log too, so the first idea here had to clear the bar for a fifteenth
attempt.

The engine check passed first: 0 of 60 random strategies got through, even with free trading; a strategy that
peeks at the future was caught; a planted 1% edge was found, and nothing was found when none was planted.

A **canary** account trades live order books with rules that have no edge. It is there to test the paper trader
and is not a candidate.

## How it works

```
 idea ──► sandbox ──► development test ──► attacks ──► critic ──► locked slice ──► paper trading ──► label
          no peeking   beats the S&P       no best      argues     one look,        live order       "ready for
          no network   after all costs     coin, 2x     it is      ever             books, kill      a small real-
                       and all attempts    costs ...    fake                        rules            money test"
```

- **One engine for every strategy.** Rules decide at the close of a 4-hour bar and trade at the open of the
  next. Fees, spread, market impact, hourly funding, minimum order size, delistings and liquidations are all
  charged. The slippage model is fitted to order books this project records ([costs](docs/COSTS.md)).
- **The engine has to prove itself first.** 60 random strategies must fail, a strategy that peeks at the
  future must be caught, and a planted fake edge must be found, or no test is allowed to run.
- **Every attempt counts.** A permanent, hash-chained log records each test before it runs. The more ideas
  have been tried, the better the next one has to be.
- **Eight months of history are locked away.** Each idea gets one look at them, after passing everything else.
- **AI proposes, code decides.** Once a week Claude writes a few new ideas and argues against survivors. It has
  no tools, and what it writes runs in a sandbox that cannot reach the engine, the locked data or the log.
  Testing, recording and paper trading use no AI. Its own share of the Claude subscription is capped at 20% of
  the weekly and of any 5-hour limit.
- **Paper trading is made to hurt.** Orders wait two seconds, then fill against a fresh real order book, with
  partial fills and funding. Old quotes are refused. Kill rules stop a strategy for good.
- **It is loud when something breaks.** The dashboard turns red on stale data, missed decisions or a failed
  backup. If the whole machine goes silent, a check on GitHub fails and sends an email.

[docs/DESIGN.md](docs/DESIGN.md) has the details, including what the tests can and cannot detect and the
bugs that independent reviewers found. All thresholds were written down before the first test, in
[config/thresholds.toml](config/thresholds.toml).

## Find your way around

| Folder | What is in it |
|---|---|
| [`gauntlet/data`](gauntlet/data) | history download, live recorder, the vault that holds the locked slice |
| [`gauntlet/engine`](gauntlet/engine) | simulator, costs, statistics, sandbox, look-ahead check, engine self-check |
| [`gauntlet/research`](gauntlet/research) | trial log, pass rules, attacks, judge, weekly idea search |
| [`gauntlet/paper`](gauntlet/paper) | paper trader, fills, kill rules, comparison with the backtest |
| [`gauntlet/report`](gauntlet/report) | dashboard, weekly summary, health checks, backup |
| [`strategies`](strategies) | one folder per strategy: the code and its written rules |
| [`config`](config) | all settings, and the frozen pass, fail and kill thresholds |
| [`deploy`](deploy) | installer, systemd services, secret scan, watchdog |
| [`tests`](tests) | money maths, sandbox escapes, crashes and restarts |

## Run it

Python 3.12. The only runtime dependency is numpy.

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                                  # the tests need no downloads
.venv/bin/python -m gauntlet.data.backfill        # full history: hours, because the venue limits the rate
.venv/bin/python -m gauntlet.research.cli seal    # lock the locked slice away, once
.venv/bin/python -m gauntlet.engine.selfcheck     # prove the engine
.venv/bin/python -m gauntlet.research.cli develop premium_snapback
```

[docs/OPERATIONS.md](docs/OPERATIONS.md) covers the always-on setup, testing an idea by hand, and recovery.

## Known limits

- **It misses modest edges.** With eight locked months, a strategy with a true Sharpe ratio of 1 passes the
  first locked look only about 14% of the time, and one of 2 about 37%. That is the price of rarely being fooled.
- **Costs in backtests are an estimate.** Old order books cannot be bought back, so the slippage model comes
  from recent recordings. Double costs is a mandatory test for that reason.
- **Paper is not real.** Paper orders do not move the market or lose a race to another trader, and paper
  accounts are not liquidated by the venue; the kill rules act long before that point.
- **Backtests ignore lot sizes.** The venue trades some coins in steps worth several dollars (ZEC, PAXG and LIT
  at the time of writing), so small paper positions there differ a little from the backtest.
- **One venue, one kind of data.** Everything here trades Hyperliquid perps on 4-hour bars, and history starts
  in September 2024. An edge that lives in minutes is invisible to it.
- **Few calm years.** Two years of crypto history is one market cycle at best.

## Data

Prices and funding come from Hyperliquid's public API and the S&P 500 total return index from Yahoo Finance.
Funding before August 2026 comes from [ironflow/hyperliquid-funding](https://huggingface.co/datasets/ironflow/hyperliquid-funding)
(CC BY-NC 4.0), checked against the official API on random samples. No data is stored in this repository.

Research project, not financial advice.
