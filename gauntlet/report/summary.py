"""Collect everything worth showing. The dashboard, the weekly report and the backup all use this."""

import sqlite3
import time
from dataclasses import asdict

from gauntlet.config import scrub
from gauntlet.paper import compare, forward
from gauntlet.paper import db as records
from gauntlet.paper.trader import CANARY
from gauntlet.report import health
from gauntlet.research import gates, judge, ledger, strategies


def _tested(entries: list[dict]) -> list[dict]:
    """Every strategy ever judged, newest first."""
    out = []
    for name, verdict in judge.labels(entries).items():
        mine = {e["kind"]: e for e in entries if e.get("trial") == verdict["trial"]}
        on_disk = name in strategies.names()
        out.append({
            "name": name,
            "title": strategies.load(name).rules.splitlines()[0].lstrip("# ") if on_disk else name,
            "label": verdict["label"],
            "reason": verdict["reason"],
            "tested": mine["trial"]["t"],
            "attempts": mine.get("development_result", {}).get("attempts"),
            "development": mine.get("development_result", {}).get("summary"),
            "locked": mine.get("locked_result", {}).get("summary"),
            "failed": [c["name"] for kind in ("development_result", "attack_result", "locked_result")
                       for c in mine.get(kind, {}).get("checks", []) if not c["passed"]],
            "critic": mine.get("critic", {}).get("argument"),
        })
    return sorted(out, key=lambda s: -s["tested"])


def _account(db: sqlite3.Connection, account: sqlite3.Row) -> dict:
    progress = forward.measure(db, account)
    held = records.positions(db, account["strategy"])
    return {
        "strategy": account["strategy"],
        "is_strategy": account["kind"] != CANARY,
        "status": account["status"],
        "reason": account["reason"],
        "started": account["started"],
        "bankroll": account["bankroll"],
        "equity": round(records.equity_of(db, account), 2),
        "positions": [{"coin": p["coin"], "usd": round(p["units"] * p["mark"], 2),
                       "pnl": round(p["pnl"], 2)} for p in held],
        "forward": asdict(progress) if progress else None,
        "checks": [c.as_dict() for c in forward.checks(progress)] if progress else [],
        "judged_after": forward.judging_day(records.expected(account)),
        "comparison": compare.latest(db, account["strategy"]),
    }


def _accounts() -> tuple[list[dict], list[health.Health]]:
    """Every paper account, and a failed check for each one that could not be shown."""
    db, shown, problems = records.connect(), [], []
    for account in records.accounts(db):
        try:
            shown.append(_account(db, account))
        except Exception as e:
            detail = scrub(f"cannot be shown: {type(e).__name__}: {e}")[:200]
            problems.append(health.Health(f"Account {account['strategy']}", False, detail))
    db.close()
    return shown, problems


def collect() -> dict:
    accounts, problems = _accounts()
    checks = health.check() + problems
    try:
        entries = ledger.read()
    except (ledger.Tampered, KeyError, ValueError):
        entries = []  # the health check reports the damage; nothing is shown from a damaged log
    looks = ledger.locked_looks(entries)
    tested = _tested(entries)
    runs = ledger.of_kind("ai_run_finished", entries)
    return {
        "t": int(time.time() * 1000),
        "ok": all(c.ok for c in checks),
        "health": [c.as_dict() for c in checks],
        "attempts": ledger.attempts(entries),
        "tested_here": len(tested),
        "survivors": sum(s["label"] != judge.REJECTED for s in tested),
        "locked_looks": looks,
        "next_locked_p": gates.locked_p_limit(looks + 1),
        "strategies": tested,
        "accounts": accounts,
        "last_search": runs[-1] if runs else None,
        "earlier_work": [i for e in ledger.of_kind("earlier_work", entries) for i in e["ideas"]],
    }
