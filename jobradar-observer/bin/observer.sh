#!/usr/bin/env bash
# Runs the observer in the foreground, its output in observer.log (restarted past 5 MB).
# Builds first when there is no build yet. It reads JobRadar's files and writes none of them.
log="$HOME/.local/share/jobradar-observer/observer.log"
mkdir -p "$(dirname "$log")"
if [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt 5242880 ]; then
    mv -f "$log" "$log.1"
fi
echo "=== observer start $(date -Is) ===" >> "$log"
cd "$HOME/jobradar-system/jobradar-observer" || exit 1
# Ask JobRadar uses LangChain; nothing of it goes to LangSmith (the code forces this off too).
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
# Qdrant + local ONNX embeddings are disabled by default to keep Observer light (~1.5 GB RAM saved).
export OBSERVER_QDRANT="${OBSERVER_QDRANT-}"
if [ ! -f api/dist/main.js ] || [ ! -f web/dist/index.html ]; then
    npm run build >> "$log" 2>&1 || exit 1
fi
exec node api/dist/main.js >> "$log" 2>&1
