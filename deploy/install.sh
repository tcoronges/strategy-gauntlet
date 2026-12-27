#!/usr/bin/env bash
# Install or update the machine on the Mac mini. Run it there, from the repository folder.
# Safe to repeat. Needs no root: everything runs as systemd user services.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -z "${GAUNTLET_PULLED:-}" ]; then
    git pull --rebase --quiet || { git rebase --abort; exit 1; }
    GAUNTLET_PULLED=1 exec deploy/install.sh "$@"  # the pull may have changed this script
fi
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --quiet --editable .

units="$HOME/.config/systemd/user"
mkdir -p "$units"
cp deploy/systemd/gauntlet-* "$units/"
systemctl --user daemon-reload

if [ "${1:-}" = "--no-start" ]; then
    exit 0
fi
systemctl --user enable --now gauntlet-daily.timer gauntlet-weekly.timer gauntlet-backup.timer
for name in recorder paper dashboard; do
    systemctl --user enable "gauntlet-$name.service"
    systemctl --user restart "gauntlet-$name.service"
done
systemctl --user --no-pager list-units 'gauntlet-*'
