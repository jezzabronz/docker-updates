#!/bin/sh
# Builds the image, then really updates a throwaway container from an old image to a new one.
set -eu
cd "$(dirname "$0")/.."
T=$(mktemp -d); IMG=docker-updates-smoke; PORT=${SMOKE_PORT:-18102}; APP=docker-updates-smoke-app
NEW=nginx:1.27-alpine; OLD=nginx:1.27.0-alpine
had=$(docker images -q "$NEW"; docker images -q "$OLD")
[ -z "$had" ] || { echo "nginx 1.27 is already on this machine, so this test won't touch it"; exit 1; }
clean() {
  code=$?
  [ $code = 0 ] || docker logs --tail 30 "$IMG" 2>&1 || true
  docker rm -f "$IMG" >/dev/null 2>&1 || true
  (cd "$T/app" 2>/dev/null && docker compose down -v >/dev/null 2>&1) || true
  docker rmi "$NEW" "$OLD" "$IMG" >/dev/null 2>&1 || true
  rm -rf "$T"
}
trap clean EXIT
docker build -q -t "$IMG" . >/dev/null & build=$!
docker pull -q "$OLD" >/dev/null
wait $build
docker tag "$OLD" "$NEW"
mkdir "$T/app"
echo 'WORD=kept' > "$T/app/.env"
cat > "$T/app/docker-compose.yml" <<Y
services:
  web:
    image: $NEW
    container_name: $APP
    environment: {WORD: "\${WORD}"}
    ports: ["18103:80"]
    volumes: [/anon]
Y
(cd "$T/app" && docker compose up -d >/dev/null 2>&1)
docker exec "$APP" sh -c 'echo data > /anon/file'
docker run -d --name "$IMG" -p "$PORT:8102" --add-host host.docker.internal:host-gateway -v /var/run/docker.sock:/var/run/docker.sock -v "$T:$T:ro" "$IMG" >/dev/null
field() { curl -fs "http://127.0.0.1:$PORT/api/containers" | python3 -c "
import json,sys
c=next((c for c in json.load(sys.stdin)['containers'] if c['name']=='$APP'),{})
print($1)"; }
until_is() { for i in $(seq 90); do [ "$(field "$1" 2>/dev/null)" = "$2" ] && { echo "ok   $3"; return; }; sleep 1; done; echo "FAIL $3: $(field "$1")"; exit 1; }
until_is "c.get('status')" update "sees the update"
until_is "c.get('link')" "http://{host}:18103/" "finds the web page"
curl -fs -X POST -H 'X-Docker-Updates: 1' "http://127.0.0.1:$PORT/api/update/$APP" >/dev/null
until_is "(c.get('job') or {}).get('state')" done "updates it"
until_is "c.get('status')" current "shows it as up to date"
[ "$(docker exec "$APP" sh -c 'echo $WORD; cat /anon/file' | tr '\n' ' ')" = "kept data " ] && echo "ok   settings and data kept"
docker exec "$APP" nginx -v 2>&1 | grep -qv '1\.27\.0$' && echo "ok   newer version running"
