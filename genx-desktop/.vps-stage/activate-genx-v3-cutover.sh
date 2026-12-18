#!/usr/bin/env bash
set -Eeuo pipefail

candidate=/home/administrator/.genx-v3-release-candidate-20261119
backend=/home/administrator/genx_website/backend
nginx_config=/etc/nginx/sites-available/genx
backup="/home/administrator/.genx-v3-cutover-backup-$(date -u +%Y%m%dT%H%M%SZ)"
backend_changed=0
nginx_changed=0

rollback() {
    local status=$?
    trap - ERR INT TERM
    if [ "$backend_changed" -eq 0 ] && [ "$nginx_changed" -eq 0 ]; then
        echo "Preflight failed before production changes; no rollback was needed." >&2
        exit "$status"
    fi
    if [ "$nginx_changed" -eq 1 ]; then
        sudo install -o root -g root -m 0644 "$backup/nginx-genx" "$nginx_config" || true
        sudo nginx -t && sudo systemctl reload nginx || true
    fi
    if [ "$backend_changed" -eq 1 ]; then
        cp -a "$backup/subscriptions_router.py" "$backend/app/routers/subscriptions_router.py"
        cp -a "$backup/payments_router.py" "$backend/app/routers/payments_router.py"
        sudo systemctl restart genx-backend.service || true
    fi
    echo "Cutover failed; rollback attempted. Backup: $backup" >&2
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

test -f "$candidate/standalone/server.js"
test -f "$candidate/standalone/.next/BUILD_ID"
test -f "$candidate/billing/subscriptions_router.py"
test -f "$candidate/billing/payments_router.py"
test -f "$candidate/nginx-genx-v3"
grep -q 'location /api/' "$candidate/nginx-genx-v3"
grep -q 'location /bridge/' "$candidate/nginx-genx-v3"
grep -q '127.0.0.1:3001' "$candidate/nginx-genx-v3"

check_sha "$candidate/billing/subscriptions_router.py" 6c339fd3d806523d96c757bcb03088cc03d0a8f9db44de44b97deb3cfc319109
check_sha "$candidate/billing/payments_router.py" bea9a2d4cd6b092036eba7a3e179eee244a0eab05bfc241dd63467565b447f23
check_sha "$candidate/nginx-genx-v3" 3496001e28a0477e35908f6717393acb2b55cf4094cfc531c9a9421c4befc448
check_sha "$backend/app/routers/subscriptions_router.py" d4f94df707543349b73b23bb676693d2606fb52875a77d23ba26157faef569af
check_sha "$backend/app/routers/payments_router.py" f7cfb7bd271f18f08d68ffba49c0360c1fc0c8751ed72ea42ec68c81e2bc648e
check_sha "$nginx_config" fe6c10dada775fe8370b163939878046b73b084f827482daa99ea6052c0e0c05

systemctl --user is-active --quiet genx-frontend-v3-candidate.service
curl -fsS --max-time 5 http://127.0.0.1:3001/login >/dev/null
build_id=$(cat "$candidate/standalone/.next/BUILD_ID")
curl -fsS --max-time 10 http://127.0.0.1:3001/ | grep -F "$build_id" >/dev/null
curl -fsS --max-time 5 http://127.0.0.1:8000/health >/dev/null
curl -fsS --max-time 5 http://127.0.0.1:3000/login >/dev/null
curl --resolve genx.vortech.markets:443:127.0.0.1 \
    -fsS --max-time 8 https://genx.vortech.markets/health >/dev/null

mkdir -m 0700 "$backup"
cp -a "$backend/app/routers/subscriptions_router.py" "$backup/subscriptions_router.py"
cp -a "$backend/app/routers/payments_router.py" "$backup/payments_router.py"
sudo cp "$nginx_config" "$backup/nginx-genx"

backend_changed=1
install -m 0644 "$candidate/billing/subscriptions_router.py" "$backend/app/routers/subscriptions_router.py"
install -m 0644 "$candidate/billing/payments_router.py" "$backend/app/routers/payments_router.py"
"$backend/venv/bin/python" -m py_compile \
    "$backend/app/routers/subscriptions_router.py" \
    "$backend/app/routers/payments_router.py"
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
sudo install -o root -g root -m 0644 "$candidate/nginx-genx-v3" "$nginx_config"
sudo nginx -t
sudo systemctl reload nginx

curl --resolve genx.vortech.markets:443:127.0.0.1 \
    -fsS --max-time 10 https://genx.vortech.markets/health >/dev/null
curl --resolve genx.vortech.markets:443:127.0.0.1 \
    -fsS --max-time 15 https://genx.vortech.markets/ | grep -F "$build_id" >/dev/null
curl --resolve genx.vortech.markets:443:127.0.0.1 \
    -fsS --max-time 10 https://genx.vortech.markets/login >/dev/null
operator_status=$(curl --resolve genx.vortech.markets:443:127.0.0.1 \
    -sS --max-time 5 -o /dev/null -w '%{http_code}' \
    https://genx.vortech.markets/api/bridge/operator/users)
if [ "$operator_status" != "401" ]; then
    echo "Expected public unauthenticated operator API to return 401; got $operator_status." >&2
    false
fi

echo "Production-v3 is serving at https://genx.vortech.markets; bridge and API routes remain on port 8000."
echo "Unauthenticated operator API returned 401. Rollback files: $backup"
if ! grep -Eq '^GENX_ENGINE_TOKEN=.+$' "$backend/.env"; then
    echo "Signal distribution remains unavailable: GENX_ENGINE_TOKEN is not configured."
fi
echo "Live trading remains disabled by the desktop demo-only execution guard."
trap - ERR INT TERM
