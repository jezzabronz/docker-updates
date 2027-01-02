#!/bin/sh
# Builds the image, then checks the key, https, and that Fresh Cargo really replaces itself, and puts itself back if the new version is broken.
set -eu
cd "$(dirname "$0")/.."
T=$(mktemp -d); N=fresh-cargo-self-test; PORT=${SMOKE_PORT:-18112}; KEY=$(openssl rand -hex 32); URL=https://127.0.0.1:$PORT
bad() { echo "FAIL $1"; exit 1; }
clean() {
  code=$?
  [ $code = 0 ] || docker logs --tail 30 "$N" 2>&1 || true
  (cd "$T/app" && docker compose down -v >/dev/null 2>&1) || true
  docker rmi "$N:run" "$N:one" "$N:two" "$N:broken" >/dev/null 2>&1 || true
  rm -rf "$T" 2>/dev/null || true
}
trap clean EXIT
docker build -q -t "$N:one" --build-arg VERSION=1.0.1 . >/dev/null
docker build -q -t "$N:two" --build-arg VERSION=1.0.2 . >/dev/null
printf 'FROM %s:two\nENV APP_VERSION=1.0.3\nCMD ["sh", "-c", "echo it is broken; exit 1"]\n' "$N" | docker build -q -t "$N:broken" - >/dev/null
docker tag "$N:one" "$N:run"
mkdir "$T/app"
sed -e "s#ghcr.io/.*#$N:run#" -e "s/container_name: .*/container_name: $N/" docker-compose.yml > "$T/app/docker-compose.yml"
printf 'STACKS_DIR=%s\nPORT=%s\nACCESS_KEY=%s\nHTTPS=1\nFIND_LINKS=0\n' "$T" "$PORT" "$KEY" > "$T/app/.env"
mkdir "$T/app/config"
(cd "$T/app" && docker compose up -d >/dev/null 2>&1)
ask() { curl -ks -m 5 "$@"; }
mine() { ask -H "X-Fresh-Cargo-Key: $KEY" "$URL/api/containers" | python3 -c "
import json,sys
d=json.load(sys.stdin); c=next(c for c in d['containers'] if c['name']=='$N'); print($1)"; }
until_is() { for i in $(seq "${4:-60}"); do [ "$(mine "$1" 2>/dev/null)" = "$2" ] && { echo "ok   $3"; return; }; sleep 1; done; echo "FAIL $3: $(mine "$1")"; exit 1; }
until_is "d['version'], c['self'], c['link']" "1.0.1 True " "answers over https with the key"
[ "$(ask -o /dev/null -w '%{http_code}' "$URL/")" = 403 ] && ! ask "$URL/" | grep -qi cargo || bad "refuses without it"; echo "ok   refuses without it"
ask "http://127.0.0.1:$PORT/health" >/dev/null && bad "no plain http"; echo "ok   no plain http"
curl -s -m 5 --cacert "$T/app/config/tls/cert.pem" -o /dev/null "$URL/health" || bad "its certificate can be checked"; echo "ok   its certificate can be checked"
[ "$(stat -c %a "$T/app/config/tls/key.pem")" = 600 ] || bad "its private key is private"; echo "ok   its private key is private"
for i in $(seq 40); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$N")" = healthy ] && break; sleep 1; done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$N")" = healthy ] || bad "healthy over https"; echo "ok   healthy over https"
cert=$(sha256sum < "$T/app/config/tls/cert.pem")
# The same call the Update button ends in, from inside the container that is about to be replaced.
swap() { docker tag "$N:$1" "$N:run"; docker exec "$N" python3 -c "
import sys; sys.path.insert(0, '/app')
import server as s
s.replace_self(next(c for c in s.containers() if c['name'] == '$N'))" >/dev/null 2>&1 || true; }
was=$(docker inspect -f '{{.Id}}' "$N")
swap two
until_is "d['version'], (c['job'] or {}).get('state'), (c['job'] or {}).get('text')" "1.0.2 done Updated" "replaces itself" 90
[ "$was" != "$(docker inspect -f '{{.Id}}' "$N")" ] || bad "really replaced"
[ "$cert" = "$(sha256sum < "$T/app/config/tls/cert.pem")" ] || bad "keeps its certificate"; echo "ok   keeps its certificate"
swap broken
until_is "d['version'], (c['job'] or {}).get('state'), 'put back' in (c['job'] or {}).get('text','')" "1.0.2 failed True" "puts itself back when the new version is broken" 120
sleep 2; [ -z "$(docker ps -aq --filter label=fresh-cargo.helper)" ] || bad "leaves no helper behind"; echo "ok   leaves no helper behind"
