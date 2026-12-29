#!/bin/sh
# Builds the image, then really updates a throwaway container from an old image to a new one.
set -eu
cd "$(dirname "$0")/.."
T=$(mktemp -d); IMG=fresh-cargo-smoke; PORT=${SMOKE_PORT:-18102}; APP=fresh-cargo-smoke-app
NEW=nginx:1.27-alpine; OLD=nginx:1.27.0-alpine
had=$(docker images -q "$NEW"; docker images -q "$OLD")
[ -z "$had" ] || { echo "nginx 1.27 is already on this machine, so this test won't touch it"; exit 1; }
bad() { echo "FAIL $1"; exit 1; }
clean() {
  code=$?
  [ $code = 0 ] || docker logs --tail 30 "$IMG" 2>&1 || true
  docker rm -f "$IMG" >/dev/null 2>&1 || true
  (cd "$T/app" 2>/dev/null && docker compose down -v >/dev/null 2>&1) || true
  docker rmi "$NEW" "$OLD" "${OLDID:-$OLD}" "$IMG" >/dev/null 2>&1 || true
  rm -rf "$T" 2>/dev/null || true
}
trap clean EXIT
docker build -q -t "$IMG" . >/dev/null & build=$!
docker pull -q "$OLD" >/dev/null
wait $build
OLDID=$(docker image inspect -f "{{.Id}}" "$OLD")
docker tag "$OLD" "$NEW"
docker rmi "$OLD" >/dev/null   # so the update leaves an image with no name, as in real life
mkdir "$T/app" "$T/config"
echo 'WORD=kept' > "$T/app/.env"
cat > "$T/app/docker-compose.yml" <<Y
services:
  web:
    image: $NEW
    container_name: $APP
    environment: {WORD: "\${WORD}"}
    ports: ["18103:80", "18104:80"]
    volumes: [/anon]
Y
(cd "$T/app" && docker compose up -d >/dev/null 2>&1)
docker exec "$APP" sh -c 'echo data > /anon/file'
docker run -d --name "$IMG" -p "$PORT:8102" --add-host host.docker.internal:host-gateway -v /var/run/docker.sock:/var/run/docker.sock -v "$T:$T:ro" -v "$T/config:/config" "$IMG" >/dev/null
field() { curl -fs "http://127.0.0.1:$PORT/api/containers" | python3 -c "
import json,sys
c=next((c for c in json.load(sys.stdin)['containers'] if c['name']=='$APP'),{})
print($1)"; }
until_is() { for i in $(seq 90); do [ "$(field "$1" 2>/dev/null)" = "$2" ] && { echo "ok   $3"; return; }; sleep 1; done; echo "FAIL $3: $(field "$1")"; exit 1; }
until_is "c.get('status')" update "sees the update"
until_is "[p['port'] for p in c.get('pages',[])], c.get('link')" "[18103, 18104] " "finds both web pages and doesn't guess"
curl -fs -X POST -H 'X-Fresh-Cargo: 1' -d '{"port": 18104}' "http://127.0.0.1:$PORT/api/page/$APP" >/dev/null
docker restart -t 1 "$IMG" >/dev/null
until_is "c.get('link')" "http://{host}:18104/" "remembers the chosen page after a restart"
curl -fs "http://127.0.0.1:$PORT/api/logs/$APP" | grep -q 'start worker process' || bad "shows the logs"; echo "ok   shows the logs"
until_is "c.get('status')" update "still sees the update"
curl -fs -X POST -H 'X-Fresh-Cargo: 1' "http://127.0.0.1:$PORT/api/update/$APP" >/dev/null
until_is "(c.get('job') or {}).get('state')" done "updates it"
until_is "c.get('status')" current "shows it as up to date"
[ "$(docker exec "$APP" sh -c 'echo $WORD; cat /anon/file' | tr '\n' ' ')" = "kept data " ] || bad "settings and data kept"; echo "ok   settings and data kept"
docker exec "$APP" nginx -v 2>&1 | grep -qv '1\.27\.0$' || bad "newer version running"; echo "ok   newer version running"
# Removing old images affects the whole machine, so this part only runs on GitHub's throwaway one.
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  old() { curl -fs "http://127.0.0.1:$PORT/api/containers" | python3 -c "import json,sys; o=json.load(sys.stdin)['old']; print($1)"; }
  [ "$(old "o['count'] > 0 and o['bytes'] > 0")" = True ] || bad "counts old images"; echo "ok   counts old images"
  docker tag "$NEW" keep-me:1
  curl -fs -X POST -H 'X-Fresh-Cargo: 1' "http://127.0.0.1:$PORT/api/remove-old-images" >/dev/null
  for i in $(seq 60); do [ "$(old "o['state']")" = done ] && break; sleep 1; done
  [ "$(old "o['state'] == 'done' and o['count'] == 0 and o['text'] > 0")" = True ] || bad "removes them and says how much was freed"; echo "ok   removes them and says how much was freed"
  docker image inspect keep-me:1 >/dev/null && docker exec "$APP" true || bad "named images and containers untouched"; echo "ok   named images and containers untouched"
  docker rmi keep-me:1 >/dev/null
fi
