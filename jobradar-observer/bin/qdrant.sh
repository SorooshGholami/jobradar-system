#!/usr/bin/env bash
# Runs Qdrant (installed in ~/jobradar-system/qdrant/bin, data in ~/.local/share/qdrant) in the
# foreground for the observer's semantic search: HTTP on 127.0.0.1:6333 only, no gRPC, no
# telemetry. Output in ~/.local/share/jobradar-observer/qdrant.log (restarted past 5 MB).
data="$HOME/.local/share/qdrant"
log="$HOME/.local/share/jobradar-observer/qdrant.log"
mkdir -p "$(dirname "$log")" "$data/storage" "$data/snapshots"
if [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt 5242880 ]; then
    mv -f "$log" "$log.1"
fi
# Written at every start so the paths follow $HOME. grpc_port null turns gRPC off.
cat > "$data/config.yaml" <<YAML
log_level: WARN
telemetry_disabled: true
storage:
  storage_path: $data/storage
  snapshots_path: $data/snapshots
service:
  host: 127.0.0.1
  http_port: 6333
  grpc_port: null
  enable_cors: false
YAML
echo "=== qdrant start $(date -Is) ===" >> "$log"
cd "$data" || exit 1
exec "$HOME/jobradar-system/qdrant/bin/qdrant" --config-path "$data/config.yaml" >> "$log" 2>&1
