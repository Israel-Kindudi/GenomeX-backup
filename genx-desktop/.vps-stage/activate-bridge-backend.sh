#!/usr/bin/env bash
set -Eeuo pipefail

stage=/home/administrator/.genx-bridge-deploy-20261119-1840
backend=/home/administrator/genx_website/backend
bridge=/home/administrator/genx/bridge
nginx_config=/etc/nginx/sites-available/genx
backup="/home/administrator/.genx-bridge-backup-$(date -u +%Y%m%dT%H%M%SZ)"
source_changed=0
nginx_changed=0
check_only=0

if [ "${1:-}" = "--check-only" ]; then
    check_only=1
fi

rollback() {
    local status=$?
    trap - ERR INT TERM
    if [ "$nginx_changed" -eq 1 ]; then
        sudo install -o root -g root -m 0644 "$backup/nginx-genx" "$nginx_config" || true
        sudo nginx -t && sudo systemctl reload nginx || true
    fi
    if [ "$source_changed" -eq 1 ]; then
        cp -a "$backup/main.py" "$backend/app/main.py"
        cp -a "$backup/auth_router.py" "$backend/app/routers/auth_router.py"
        cp -a "$backup/bridge_server.py" "$bridge/bridge_server.py"
        cp -a "$backup/bus_consumer.py" "$bridge/bus_consumer.py"
        cp -a "$backup/client_protocol.py" "$bridge/client_protocol.py"
        rm -f "$backend/app/bridge_ops.py"
        sudo systemctl restart genx-backend.service || true
    fi
    echo "Activation failed; rollback attempted. Backup: $backup" >&2
    exit "$status"
}
trap rollback ERR INT TERM

check_sha() {
    local file=$1
    local expected=$2
    local actual
    actual=$(sha256sum "$file" | cut -d ' ' -f1)
    if [ "$actual" != "$expected" ]; then
        echo "Unexpected source revision: $file" >&2
        return 1
    fi
}

test -f "$stage/backend/app/main.py"
test -f "$stage/backend/app/bridge_ops.py"
test -f "$stage/backend/app/routers/auth_router.py"
test -f "$stage/genx/bridge/bridge_server.py"
test -f "$stage/genx/bridge/bus_consumer.py"
test -f "$stage/genx/bridge/client_protocol.py"
test -f "$stage/nginx-genx-bridge"
test ! -e "$backend/app/bridge_ops.py"
check_sha "$backend/app/main.py" e9125ca3dc6861bba8b74aa5218a07484319b7ab640791992908423e48841be9
check_sha "$backend/app/routers/auth_router.py" 9e99f0e0bc33f264b767ca2b48c44a95c578e3e352b6856fdd39ac569f6db701
check_sha "$bridge/bridge_server.py" 746851bf03a53b505a30fa1869fb3559bcfcafe66ddd8ba28f2d8f5a887a3b35
check_sha "$bridge/bus_consumer.py" a97d6c318c78e676c452de63452787cbb6af9e79647fd8171ce2e4b6efc4f318
check_sha "$bridge/client_protocol.py" 4be36c5c253a62a05c1890f31f9a05d34d27e3b7fabb0b053548ad4be44d626a
check_sha "$nginx_config" 66b6bd4224f8337ea6deaff17e47cd24417dc2ba2011747127e6dc3902ea3d7a

curl -fsS --max-time 5 http://127.0.0.1:8000/health >/dev/null
curl -fsS --max-time 5 http://127.0.0.1:3000/login >/dev/null
if ! grep -Eq '^GENX_ENGINE_TOKEN=.+$' "$backend/.env"; then
    echo "WARNING: GENX_ENGINE_TOKEN is missing; licensing can start, but signal delivery remains unavailable." >&2
fi
if [ "$check_only" -eq 1 ]; then
    echo "Preflight passed; no production files or services were changed."
    exit 0
fi

mkdir -m 0700 "$backup"
cp -a "$backend/app/main.py" "$backup/main.py"
cp -a "$backend/app/routers/auth_router.py" "$backup/auth_router.py"
cp -a "$bridge/bridge_server.py" "$backup/bridge_server.py"
cp -a "$bridge/bus_consumer.py" "$backup/bus_consumer.py"
cp -a "$bridge/client_protocol.py" "$backup/client_protocol.py"
sudo cp "$nginx_config" "$backup/nginx-genx"

source_changed=1
install -m 0644 "$stage/backend/app/main.py" "$backend/app/main.py"
install -m 0644 "$stage/backend/app/bridge_ops.py" "$backend/app/bridge_ops.py"
install -m 0644 "$stage/backend/app/routers/auth_router.py" "$backend/app/routers/auth_router.py"
install -m 0644 "$stage/genx/bridge/bridge_server.py" "$bridge/bridge_server.py"
install -m 0644 "$stage/genx/bridge/bus_consumer.py" "$bridge/bus_consumer.py"
install -m 0644 "$stage/genx/bridge/client_protocol.py" "$bridge/client_protocol.py"
"$backend/venv/bin/python" -m py_compile \
    "$backend/app/main.py" "$backend/app/bridge_ops.py" "$backend/app/routers/auth_router.py" \
    "$bridge/bridge_server.py" "$bridge/bus_consumer.py" "$bridge/client_protocol.py"
sudo systemctl restart genx-backend.service

healthy=0
for attempt in $(seq 1 20); do
    if curl -fsS --max-time 3 http://127.0.0.1:8000/health >/dev/null; then
        healthy=1
        break
    fi
    sleep 2
done
if [ "$healthy" -ne 1 ]; then
    echo "Backend health check did not recover." >&2
    false
fi

operator_status=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' \
    http://127.0.0.1:8000/api/bridge/operator/users)
if [ "$operator_status" != "401" ]; then
    echo "Expected unauthenticated operator API to return 401; got $operator_status." >&2
    false
fi

nginx_changed=1
sudo install -o root -g root -m 0644 "$stage/nginx-genx-bridge" "$nginx_config"
sudo nginx -t
sudo systemctl reload nginx
curl -fsS --max-time 5 https://genx.vortech.markets/health >/dev/null

echo "Bridge backend activated; existing v2 frontend route remains on port 3000."
echo "Unauthenticated operator API returned 401. Rollback files: $backup"
echo "Signal distribution is NOT ready until GENX_ENGINE_TOKEN is configured and an engine connects."
trap - ERR INT TERM
