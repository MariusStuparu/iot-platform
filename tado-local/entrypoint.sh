#!/bin/sh
# Entrypoint for tado-local: handles pairing and normal operation
set +e

STATE_DB="/data/tado-local.db"
PORT=4407

# Start a minimal health server that returns 503 on all requests.
# Keeps the TCP liveness probe happy while tado-local is not yet running.
start_health_server() {
    python3 -c "
import http.server, socketserver

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503)
        self.send_header('Content-Type', 'text/plain')
        self.end_headers()
        self.wfile.write(b'Not paired yet')
    def log_message(self, *args):
        pass

socketserver.TCPServer(('', $PORT), Handler).serve_forever()
" &
    HEALTH_PID=$!
    echo "Health server started on :$PORT (PID $HEALTH_PID)"
}

stop_health_server() {
    if [ -n "$HEALTH_PID" ]; then
        kill "$HEALTH_PID" 2>/dev/null || true
        wait "$HEALTH_PID" 2>/dev/null || true
        # Wait for the kernel to release the socket
        sleep 2
        echo "Health server stopped"
    fi
}

# Check if state DB contains actual pairing data (not just empty schema)
has_pairing() {
    [ -s "$STATE_DB" ] && python3 -c "
import sqlite3, sys
try:
    db = sqlite3.connect('$STATE_DB')
    tables = [r[0] for r in db.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()]
    for t in ('pairings', 'pairing', 'controllers'):
        if t in tables and db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] > 0:
            sys.exit(0)
    sys.exit(1)
except Exception:
    sys.exit(1)
"
}

# Mode A: State DB exists with valid pairing — normal operation
if has_pairing; then
    echo "State DB found with pairing data, starting tado-local server..."
    exec tado-local --state "$STATE_DB"
fi

# Remove stale DB (empty schema, no pairing) so tado-local can start fresh
if [ -f "$STATE_DB" ]; then
    echo "Removing stale state DB (no pairing data)..."
    rm -f "$STATE_DB"
fi

# No state DB — need pairing first
start_health_server

# Normalize PIN to XXX-XX-XXX format (strips existing dashes, then re-inserts them)
format_pin() {
    raw=$(printf '%s' "$1" | tr -d '-' | tr -d '[:space:]')
    printf '%s' "$raw" | sed 's/\(.\{3\}\)\(.\{2\}\)\(.\{3\}\)/\1-\2-\3/'
}

# Mode B: TADO_LOCAL_BRIDGE and PIN provided — automatic pairing
if [ -n "$TADO_LOCAL_BRIDGE" ] && [ -n "$TADO_LOCAL_PIN" ]; then
    TADO_LOCAL_BRIDGE=$(printf '%s' "$TADO_LOCAL_BRIDGE" | tr -d '[:space:]')
    TADO_LOCAL_PIN=$(format_pin "$TADO_LOCAL_PIN")
    echo "No state DB found. Starting automatic pairing..."

    if tado-local --state "$STATE_DB" --bridge-ip "$TADO_LOCAL_BRIDGE" --pin "$TADO_LOCAL_PIN" && has_pairing; then
        echo "Pairing successful! Starting tado-local server..."
        stop_health_server
        exec tado-local --state "$STATE_DB"
    else
        echo "Pairing failed. Cleaning up stale state DB..."
        rm -f "$STATE_DB"
        echo "Falling through to wait mode."
    fi
fi

# Mode C: No env vars — wait for manual pairing
echo "============================================"
echo "  WAITING FOR PAIRING"
echo "============================================"
echo ""
echo "No state DB and no TADO_LOCAL_BRIDGE/TADO_LOCAL_PIN env vars."
echo "To pair manually, exec into the pod:"
echo ""
echo "  kubectl -n iot exec -it deploy/tado-local -- \\"
echo "    tado-local --state /data/tado-local.db --bridge-ip <BRIDGE_IP> --pin <PIN>"
echo ""
echo "The server will auto-start within 10s after pairing."
echo "============================================"

while true; do
    if has_pairing; then
        echo "State DB detected with pairing data! Starting tado-local server..."
        stop_health_server
        exec tado-local --state "$STATE_DB"
    fi
    sleep 10
done
