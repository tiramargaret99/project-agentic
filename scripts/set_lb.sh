#!/usr/bin/env bash
set -euo pipefail

ALGO="${1:-}"
CONF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/nginx"
LB_CONF="$CONF_DIR/lb.conf"
ALGO_CONF="$CONF_DIR/lb_algo.conf"

usage() {
  echo "Usage: $0 round_robin|least_conn" >&2
  exit 1
}

case "$ALGO" in
  round_robin)
    cat > "$LB_CONF" <<'EOF'
# round_robin (default - no directive)
EOF
    cat > "$ALGO_CONF" <<'EOF'
add_header X-LB-Algo "round_robin" always;
EOF
    ;;
  least_conn)
    cat > "$LB_CONF" <<'EOF'
least_conn;
EOF
    cat > "$ALGO_CONF" <<'EOF'
add_header X-LB-Algo "least_conn" always;
EOF
    ;;
  *)
    usage
    ;;
esac

echo "Set LB algorithm to: $ALGO"

# Reload nginx so it picks up the new upstream config.
# nginx must be restarted (not just reload) after scaling to re-resolve docker DNS for 'api'.
# For algorithm-only toggle, reload is sufficient but we also support --restart.
if [ "${2:-}" = "--restart" ]; then
  docker compose restart nginx >/dev/null
  echo "nginx restarted"
else
  docker compose exec -T nginx nginx -s reload >/dev/null
  echo "nginx reloaded"
fi

# Verify
sleep 1
HEADER=$(curl -s -I http://localhost/healthz | tr -d '\r' | grep -i '^X-LB-Algo:' | awk '{print $2}' || true)
echo "Active X-LB-Algo: ${HEADER:-unknown}"
if [ "${HEADER:-}" != "$ALGO" ]; then
  echo "WARNING: expected X-LB-Algo '$ALGO' but got '${HEADER:-none}'" >&2
  exit 2
fi
