#!/usr/bin/env bash
# For the owner to run once: puts the Telegram bot token where the observer reads it for Ask from
# Telegram (~/.config/jobradar-observer/telegram.env, readable by this user only). The token is
# read without echo and is never printed. The same bot as n8n's alerts (BotFather gave it).
#   bash ~/jobradar-system/jobradar-observer/bin/telegram-token.sh
set -euo pipefail
file="$HOME/.config/jobradar-observer/telegram.env"
read -r -s -p "Telegram bot token (input hidden): " token
echo
if ! [[ "$token" =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]]; then
  echo "That does not look like a bot token (digits, a colon, then about 35 characters). Nothing was saved." >&2
  exit 1
fi
umask 077
mkdir -p "$(dirname "$file")"
printf 'TELEGRAM_BOT_TOKEN=%s\n' "$token" > "$file.tmp"
mv -f "$file.tmp" "$file"
chmod 600 "$file"
unset token
echo "Saved to $file (only you can read it). Within a minute the observer starts answering your messages to the bot."
