#!/bin/sh
# Run the secret scan before every push from this clone.
set -e
cd "$(dirname "$0")/.."
cat > .git/hooks/pre-push <<'HOOK'
#!/bin/sh
exec python3 deploy/scan_secrets.py
HOOK
chmod +x .git/hooks/pre-push
