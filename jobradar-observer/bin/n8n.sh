#!/usr/bin/env bash
# Runs n8n (installed in ~/jobradar-system/n8n) in the foreground with the settings in
# n8n/n8n.env; output in ~/.local/share/jobradar-observer/n8n.log (restarted past 5 MB).
log="$HOME/.local/share/jobradar-observer/n8n.log"
mkdir -p "$(dirname "$log")"
if [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt 5242880 ]; then
    mv -f "$log" "$log.1"
fi
echo "=== n8n start $(date -Is) ===" >> "$log"
set -a
# shellcheck source=../n8n/n8n.env
. "$HOME/jobradar-system/jobradar-observer/n8n/n8n.env"
set +a
cd "$HOME/jobradar-system/n8n" || exit 1
exec node node_modules/n8n/bin/n8n start >> "$log" 2>&1
