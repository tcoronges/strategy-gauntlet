#!/usr/bin/env bash
# Give the weekly idea search a Claude login. Run once a year, in a terminal, on the machine itself.
# The token is typed in hidden and stored in a file only you can read.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

echo "Step 1. A link appears. Open it, approve, and paste the code back here."
echo "        Claude then prints a long token that starts with sk-ant-. Copy it."
claude setup-token

echo
read -r -s -p "Step 2. Paste the token here (it stays hidden) and press Enter: " token
echo
case "$token" in
    sk-ant-*) ;;
    *) echo "That does not look like a token. Nothing was saved."; exit 1 ;;
esac
umask 077
mkdir -p "$HOME/.config/gauntlet"
printf '%s' "$token" > "$HOME/.config/gauntlet/claude_token"
clear
echo "Saved. Testing it..."
cd "$(dirname "$0")/.."
.venv/bin/python -c "from gauntlet.research.claude_client import limits
for name, limit in limits().items(): print(name, f'limit is {limit[\"used\"]:.0%} used')"
echo "It works. You can close this window."
