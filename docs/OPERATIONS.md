# Running it

## Install or update

On the machine, in `~/strategy-gauntlet`:

```bash
deploy/install.sh
```

It pulls the latest code, installs it, and starts everything as systemd user services. No root needed. The
services start by themselves after a reboot (`loginctl enable-linger` must be on for the user).

| Unit | When | Job |
|---|---|---|
| `gauntlet-recorder` | always | prices, funding and open interest every minute, order books every 10 minutes |
| `gauntlet-paper` | always | marks and kill rules every minute, funding hourly, decisions every 4 hours |
| `gauntlet-dashboard` | always | the web page |
| `gauntlet-daily` | 01:10 UTC | data update, paper against backtest, forward tests, backup |
| `gauntlet-weekly` | Sunday 05:30 UTC | idea search, weekly report |

## Look at it

- Dashboard: port 8787 on the address in `~/.config/gauntlet/env` (`GAUNTLET_DASHBOARD_HOST=...`).
- All checks in the terminal: `.venv/bin/python -m gauntlet.report.health`
- Trial log in short: `.venv/bin/python -m gauntlet.research.cli log`
- Service output: `journalctl --user -u gauntlet-paper -n 50`

GitHub runs a watchdog twice a day. It fails, and GitHub sends an email, when the last backup is older than
36 hours or reports a problem. That covers the case where the whole machine is off.

## AI use

- Off switch: `enabled = false` under `[research]` in `config/settings.toml`.
- Limits there: ideas per run, runs per week, calls per run, answer length.
- After 30 ideas in a row without a survivor the search pauses. `cli resume` continues it.
- The token lives in `~/.config/gauntlet/claude_token` (readable only by the owner), created once with
  `deploy/claude_login.sh`. It lasts a year.

## Test an idea by hand

Add `strategies/NAME/strategy.py` and `RULES.md`, commit, then:

```bash
python -m gauntlet.research.cli develop NAME
python -m gauntlet.research.cli critic NAME argument.txt     # add --fatal if the flaw is real
python -m gauntlet.research.cli locked NAME                  # the only look it will ever get
python -m gauntlet.paper.accounts start NAME
```

Every step refuses to run out of order. Do this on the machine that holds the trial log: there is only one.

## Restore after losing the machine

1. Clone the repository and run `deploy/install.sh --no-start`.
2. `git clone --branch records` the same repository elsewhere and copy `ledger.jsonl` and
   `ledger.head` to `var/`. Set `git config user.name` and `user.email` in the main clone; the weekly job commits.
3. Restore `market.db` and `vault/locked.db` from the laptop copy. The judge checks the vault against the
   fingerprint in the log. Without a copy, download again with `python -m gauntlet.data.backfill` and seal.
4. Paper records are in `paper/*.jsonl` on the same branch, one file per table.
