#!/usr/bin/env bash
# Puts the JobRadar workflows into the local n8n, published, then restarts n8n so they run.
#   bash ~/jobradar-system/jobradar-observer/n8n/import.sh <telegram chat id>
# Before it: the owner made the n8n account and a Telegram credential named
# "JobRadar Telegram bot" in the n8n page. The bot token never passes through this script:
# credentials are exported encrypted, only to read that credential's id.
set -euo pipefail
chat="${1:?usage: import.sh <telegram chat id>}"
[[ "$chat" =~ ^-?[0-9]+$ ]] || { echo "The chat id is a number, like 123456789." >&2; exit 1; }

here="$(cd "$(dirname "$0")" && pwd)"
set -a
# shellcheck source=n8n.env
. "$here/n8n.env"
set +a
n8n() { (cd "$HOME/jobradar-system/n8n" && node node_modules/n8n/bin/n8n "$@"); }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

n8n export:credentials --all --output="$work/credentials.json" > /dev/null 2>&1 || true
credential="$(node -e '
  const fs = require("fs");
  const file = process.argv[1];
  const list = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf8")) : [];
  const found = list.find((item) => item.name === "JobRadar Telegram bot" && item.type === "telegramApi");
  process.stdout.write(found ? String(found.id) : "");
' "$work/credentials.json")"
if [ -z "$credential" ]; then
  echo 'No Telegram credential named "JobRadar Telegram bot" in n8n yet.' >&2
  exit 1
fi

for file in "$here"/workflows/*.json; do
  sed -e "s/__CHAT_ID__/$chat/g" -e "s/__CREDENTIAL_ID__/$credential/g" "$file" > "$work/$(basename "$file")"
  id="$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync(process.argv[1], "utf8")).id)' "$file")"
  # Keep what the workflow remembers (e.g. the runs already reported), or a re-import resends.
  node -e '
    const fs = require("fs");
    const { DatabaseSync } = require("node:sqlite");
    const [file, id, dbPath] = process.argv.slice(1);
    if (!fs.existsSync(dbPath)) process.exit(0);
    const row = new DatabaseSync(dbPath, { readOnly: true }).prepare("SELECT staticData FROM workflow_entity WHERE id = ?").get(id);
    if (!row || !row.staticData) process.exit(0);
    const workflow = JSON.parse(fs.readFileSync(file, "utf8"));
    workflow.staticData = JSON.parse(row.staticData);
    fs.writeFileSync(file, JSON.stringify(workflow));
  ' "$work/$(basename "$file")" "$id" "$HOME/.n8n/database.sqlite"
  n8n import:workflow --input="$work/$(basename "$file")" | tail -1
  n8n publish:workflow --id="$id" | tail -1
done

# A running n8n picks up published workflows on its next start.
pkill -TERM -f '[n]8n start' || true
for _ in $(seq 1 20); do pgrep -f '[n]8n start' > /dev/null || break; sleep 1; done
setsid nohup bash "$HOME/jobradar-system/jobradar-observer/bin/n8n.sh" > /dev/null 2>&1 < /dev/null &
for _ in $(seq 1 45); do
  sleep 2
  if curl -s -m 2 http://127.0.0.1:5678/healthz | grep -q ok; then echo "n8n is up with the workflows published."; exit 0; fi
done
echo "n8n did not come back; see ~/.local/share/jobradar-observer/n8n.log" >&2
exit 1
