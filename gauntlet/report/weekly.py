"""The short weekly summary in plain language. Written by rules, not by AI.

    python -m gauntlet.report.weekly
"""

import re
import time
from pathlib import Path

from gauntlet.config import DAY_MS, REPORTS_DIR, iso
from gauntlet.report import summary


def one_line(text: str, limit: int = 400) -> str:
    return " ".join(text.split())[:limit]


def percent(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.1%}"


def plain_reason(reason: str) -> str:
    """The verdict in the log lists every failed check with its numbers. Here the first few names will do."""
    where, _, details = reason.partition(": ")
    failed = re.findall(r"(?:^|; )([^;]+?): \S+ \(limit ", details)
    if not failed:
        return one_line(reason)
    rest = f", and {len(failed) - 3} more" if len(failed) > 3 else ""
    return f"it failed {len(failed)} checks on {where} ({', '.join(failed[:3])}{rest})"


def tested_line(s: dict) -> str:
    d = s["development"]
    line = f"- **{one_line(s['title'], 100)}**: {s['label']}."
    if d:
        line += f" On history it returned {percent(d['total_return'])} against the S&P 500's "
        line += f"{percent(d['sp500_return'])}, with a worst drop of {d['max_drawdown']:.0%}."
    if s["reason"] and s["label"] == "rejected":
        line += f" Why: {plain_reason(s['reason'])}."
    return line


def account_lines(a: dict) -> list[str]:
    f = a["forward"]
    name = f"**{a['strategy']}**" + ("" if a["is_strategy"] else " (a check of the plumbing, not a strategy)")
    if a["status"] != "active":
        return [f"- {name}: stopped. {a['reason']}."]
    if not f:
        return [f"- {name}: started {iso(a['started'])[:10]}, too early to show a result. "
                f"Equity ${a['equity']:.2f} of ${a['bankroll']:.0f}."]
    line = f"- {name}: {percent(f['total_return'])} in {f['days']} days; the S&P 500 made "
    line += f"{percent(f['sp500_return'])}. {f['round_trips']} finished trades."
    if a["is_strategy"]:
        line += f" It is judged once, after {f['judged_after']} days; until then the result means nothing."
    return [line]


def last_report(now: int) -> int:
    """When the report before today's was written, so that each idea is shown once and none is missed."""
    today = iso(now)[:10]
    earlier = [f for f in REPORTS_DIR.glob("*.md") if f.stem < today]
    written = int(max(earlier).stat().st_mtime * 1000) if earlier else now - 7 * DAY_MS
    return min(written, now - 6 * DAY_MS)


def text(data: dict) -> str:
    week_ago = last_report(data["t"])
    new = [s for s in data["strategies"] if s["tested"] > week_ago]
    broken = [h for h in data["health"] if not h["ok"]]
    out = [f"# Week to {iso(data['t'])[:10]}", ""]
    if broken:
        out += ["## Something is broken", "", *(f"- {h['name']}: {h['detail']}" for h in broken), ""]
    out += ["## Tried this week", ""]
    out += [tested_line(s) for s in new] or ["Nothing was tested."]
    if (run := data["last_search"]) and run["t"] > week_ago:
        unusable = [(name, r) for name, r in run["results"].items() if "unusable" in r]
        out += [f"- {one_line(name, 60)}: {one_line(result)}" for name, result in unusable]
        out += [f"- The idea search {one_line(run['note'])}."] if run["note"] else []
    out += ["", "## Paper trading", ""]
    out += [line for a in data["accounts"] for line in account_lines(a)] or ["Nothing is paper trading."]
    ready = [s["title"] for s in data["strategies"] if s["label"] == "ready for a small real-money test"]
    out += ["", "## The score so far", ""]
    out += [f"{data['attempts']} attempts counted, {data['tested_here']} of them tested by this machine; "
            f"{data['survivors']} still alive. Each new attempt has to clear a higher bar."]
    out += [f"Ready for a small real-money test: {', '.join(ready)}." if ready
            else "Nothing is ready for real money."]
    return "\n".join(out) + "\n"


def write() -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{time.strftime('%Y-%m-%d', time.gmtime())}.md"
    path.write_text(text(summary.collect()))
    return path


def latest() -> dict | None:
    files = sorted(REPORTS_DIR.glob("*.md"))
    return {"name": files[-1].stem, "text": files[-1].read_text()} if files else None


if __name__ == "__main__":
    print(write().read_text())
