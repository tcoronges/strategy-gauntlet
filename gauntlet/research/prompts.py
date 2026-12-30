"""The text sent to Claude. Kept apart from the code that acts on the answers."""

import json

from gauntlet.engine.sandbox import MATH_NAMES, NUMPY_NAMES, SAFE_BUILTINS
from gauntlet.research import thresholds

IDEA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "short snake_case name"},
        "title": {"type": "string"},
        "summary": {"type": "string", "description": "the idea in two or three plain sentences"},
        "losing_side": {"type": "string", "description": "who loses the money, and why they keep losing it"},
        "rules": {"type": "string", "description": "exact entry, exit, sizing and hedge rules, as Markdown"},
        "code": {"type": "string", "description": "the complete strategy.py file"},
    },
    "required": ["name", "title", "summary", "losing_side", "rules", "code"],
    "additionalProperties": False,
}
IDEAS = {
    "type": "object",
    "properties": {"ideas": {"type": "array", "items": IDEA}},
    "required": ["ideas"],
    "additionalProperties": False,
}
REPAIR = {
    "type": "object",
    "properties": {"code": {"type": "string"}},
    "required": ["code"],
    "additionalProperties": False,
}
CRITIC = {
    "type": "object",
    "properties": {
        "fatal": {"type": "boolean", "description": "true only for a concrete flaw that fakes the result"},
        "argument": {"type": "string", "description": "the strongest case that the result is fake"},
    },
    "required": ["fatal", "argument"],
    "additionalProperties": False,
}

INTERFACE = f"""
The file defines PARAMS (a dict of plain numbers) and weights(panel, p). Every number that is a choice must
be in PARAMS; the only numbers allowed elsewhere are 0, 0.5, 1, 2, 4, 6, 24, 100 and guards of 1e-6 or less,
and sums or products of constants must come to one of those too. Text may only stand in p["name"] or in an
option such as kind="stable". p cannot be listed or looped over, and weights may not read PARAMS itself.
weights returns a float array [bars, coins] of target positions as a fraction of the bankroll: 0.2 is 20%
long, -0.2 is 20% short.
Bars are 4 hours. Row i is decided at the close of bar i and traded during bar i+1. An order is sent only
when a target changes from the row before, so constant targets are cheap and small daily tweaks are not.

panel fields, all [bars, coins], NaN where there is no data:
  open, high, low, close      perp prices
  volume, day_volume          US dollars traded in the bar, and in the trailing 24 hours
  premium                     perp price / oracle price - 1, average over the bar's last hour
  premium_mean                the same averaged over the whole bar
  funding                     sum of the 4 hourly funding rates paid in the bar; positive: longs pay shorts
  alive                       bool: tradable now. Coins appear 24 hours after listing and vanish on delisting
panel.hour, panel.weekday     [bars], hour (UTC) and weekday (Monday 0) at which the bar closes
panel.btc, panel.eth          column numbers of BTC and ETH, for hedging
panel.shape                   (bars, coins); about 170 to 235 coins

Hard limits: 50% of the bankroll per coin, 200% in total. The bankroll is $300 and the smallest order is
$10, so use at most about 10 positions of at least 5%. Costs are a 0.045% fee per side plus slippage:
about 0.05% each way in the busiest coins, 0.09% at $1m a day, 0.15% at $100k a day, and more in fast
markets. A round trip therefore costs 0.1% to 0.4%.

Only data up to row i may influence row i; this is tested automatically. The decision may use at most the
last 540 bars. No imports: np and math are provided. No classes, try, with, or file access. Loops over bars
are fine, loops over bars and all coins are slow. Allowed builtins: {", ".join(sorted(SAFE_BUILTINS))}.
Allowed math names: {", ".join(sorted(MATH_NAMES))}. Allowed numpy names and array methods:
{", ".join(sorted(NUMPY_NAMES))}.
"""


def ideas(count: int, history: list[dict], example: str) -> str:
    return f"""You propose trading ideas for an automated research machine. It tests every idea harshly, and
nearly all fail. Its owner has $300 to $3,000, trades perpetual futures on Hyperliquid, and cannot win any
race for speed. The only plausible edge is patience in markets too small for professionals: neglected coins,
listings, funding payments, gaps between perp and oracle prices, trend, holding for hours to days.

Propose {count} ideas that differ from each other and from everything tried before. For each one, name who is
on the losing side and why they will keep losing. If you cannot answer that convincingly, pick another idea.
Prefer few parameters, round values chosen from reasoning, and rules that trade many coins at least 100 times
in two years. Never choose a rule because you remember what a particular coin or month did.

To pass, an idea must make more than the S&P 500 (about 15% a year) on the whole bankroll after costs, with
little exposure to BTC, altcoins or stocks, a worst drawdown under 20%, and it must survive double costs, late
entry, losing its best coin and its best trades, and small changes to every parameter. The thresholds are:
{json.dumps(thresholds.load(), indent=1)}

{INTERFACE}
Example of a complete file:
```python
{example}
```

Already tried (do not repeat these or small variations of them):
{json.dumps(history, indent=1)}
"""


def repair(code: str, error: str) -> str:
    return f"""This strategy file was refused by an automatic checker. Fix only the problem reported and
keep the trading rules exactly the same.

Problem: {error}
{INTERFACE}
```python
{code}
```"""


def critic(rules: str, code: str, results: dict) -> str:
    return f"""A trading strategy has passed its tests on development history. You had no part in it. Your
job is to argue that the result is fake. Look for: rules shaped to fit the past, profit from a few coins,
trades or months, fills that could not happen in thin markets, costs that are too low for the moments when it
trades, hidden exposure to the whole market, use of data that would not have been known in time, choices built
from other numbers in the code instead of being named in PARAMS (the test that moves every setting misses
those), and a story about the losing side that does not hold up.

Set fatal to true only if you can point to a concrete flaw in the rules, the code or the numbers that makes
the result invalid. General doubt is not enough: say it in the argument and set fatal to false. The strategy
still has to pass a test on locked history and months of paper trading.

Rules:
{rules}

Code:
```python
{code}
```

Results:
{json.dumps(results, indent=1)}
"""
