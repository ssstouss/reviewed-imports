#!/usr/bin/env bash
# End-to-end check against the docker-compose stack: submit URLs, wait for the
# worker to produce drafts, approve one, and confirm exactly one product exists.
set -euo pipefail
API=${API:-http://localhost:8000}

curl -fsS -X POST "$API/imports" -H 'Content-Type: application/json' -d '{"urls": [
  "https://shop.example/items/wool-coat",
  "https://shop.example/items/linen-shirt",
  "https://shop.example/items/chelsea-boot"]}' > /dev/null

for _ in $(seq 1 60); do
  count=$(curl -fsS "$API/drafts" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')
  [ "$count" -ge 3 ] && break
  sleep 1
done
[ "$count" -ge 3 ] || { echo "expected 3 drafts, got $count"; exit 1; }

draft=$(curl -fsS "$API/drafts" | python3 -c 'import json,sys; d=json.load(sys.stdin)[0]; print(d["id"], d["version"])')
read -r id version <<< "$draft"
curl -fsS -X POST "$API/drafts/$id/approve" -H 'X-Reviewer: ci' -H 'Content-Type: application/json' \
  -d "{\"version\": $version}" > /dev/null
status=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/drafts/$id/approve" -H 'X-Reviewer: ci' \
  -H 'Content-Type: application/json' -d "{\"version\": $version}")
[ "$status" = 409 ] || { echo "second approval should conflict, got $status"; exit 1; }
products=$(curl -fsS "$API/products" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')
[ "$products" = 1 ] || { echo "expected 1 product, got $products"; exit 1; }
echo "smoke test passed: 3 drafts, 1 approval, duplicate approval rejected"
