#!/bin/bash
# Starts a visit on a prepared sprite by hand, as the dispatcher will: a
# visit token from the key proxy, the visit's file on the sprite, and the
# link to open.
#
#   KEYPROXY_ADMIN_TOKEN=… tools/demo/sprite/visit.sh SPRITE https://KEYPROXY [MINUTES] [BUDGET]
#
# Afterwards, `sprite restore -s SPRITE <ready checkpoint>` makes it ready
# for the next visit (`sprite checkpoint list -s SPRITE` names it).
set -euo pipefail
die() { echo "visit.sh: $*" >&2; exit 1; }
[ $# -ge 2 ] || die "usage: visit.sh SPRITE KEYPROXY_URL [MINUTES] [BUDGET]"
S=$1 PROXY=${2%/} MIN=${3:-30} BUDGET=${4:-2.5}
[ -n "${KEYPROXY_ADMIN_TOKEN:-}" ] || die "set KEYPROXY_ADMIN_TOKEN"
v=$(curl -sf -X POST -H "Authorization: Bearer $KEYPROXY_ADMIN_TOKEN" \
      -d "{\"budget\": $BUDGET, \"minutes\": $MIN, \"note\": \"by hand: $S\"}" "$PROXY/admin/visits") \
  || die "the key proxy didn't make a visit (is the month at its cap?)"
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
web=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
printf '%s' "$v" | python3 -c '
import json, sys
v = json.load(sys.stdin)
json.dump({"token": v["token"], "proxy": sys.argv[1], "web_token": sys.argv[2],
           "minutes": float(sys.argv[3]), "budget": v["budget"], "visit": v["id"]}, open(sys.argv[4], "w"))
' "$PROXY" "$web" "$MIN" "$W/visit.json"
chmod 600 "$W/visit.json"
sprite file push -s "$S" "$W/visit.json" /srv/visit.json
url=$(sprite info -s "$S" | grep -oE 'https://[^ ]+\.sprites\.app' | head -1)
echo "visit $(printf '%s' "$v" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'): ${url:-https://<the sprite>}/?token=$web"
