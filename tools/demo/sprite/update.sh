#!/bin/bash
# Brings a prepared sprite up to date, faster than prepare.sh: adhocdocs from
# this checkout's HEAD (with OpenCode's configuration) and the viewer, then a
# new "ready" checkpoint (the dispatcher restores the newest one at each
# visit's end).
#
#   tools/demo/sprite/update.sh SPRITE [--viewer PATH]
#
# --viewer: as for prepare.sh; by default CI's latest build on main.
# With DEMO_DISPATCHER (its URL) and DISPATCHER_ADMIN_TOKEN, the dispatcher
# then makes the sprite ready (its network policy, which a restore clears).
# The matter, OpenCode and the system packages stay as they are: for those,
# prepare.sh again. Run it while the sprite isn't lent to a visitor
# (the dispatcher's /admin/status shows), or end that visit first.
set -euo pipefail
die() { echo "update.sh: $*" >&2; exit 1; }
[ $# -ge 1 ] || die "usage: update.sh SPRITE [--viewer PATH]"
S=$1; shift
VIEWER=""
while [ $# -gt 0 ]; do
  case $1 in
    --viewer) VIEWER=$2; shift 2 ;;
    *) die "unknown option $1" ;;
  esac
done
command -v sprite >/dev/null || die "the sprite CLI isn't installed (https://docs.fly.io/sprites/)"
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[ -z "$(git -C "$REPO" status --porcelain -- src container tools/demo pyproject.toml uv.lock)" ] \
  || echo "note: uncommitted changes aren't sent; the sprite gets HEAD ($(git -C "$REPO" rev-parse --short HEAD))" >&2

W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
git -C "$REPO" archive --format=tar.gz -o "$W/src.tar.gz" HEAD
if [ -z "$VIEWER" ]; then
  run=$(gh run list -R "$(gh repo view --json nameWithOwner -q .nameWithOwner)" --workflow demo.yml \
        --branch main --status success -L 1 --json databaseId -q '.[0].databaseId')
  [ -n "$run" ] || die "no successful Demo workflow run on main to take the viewer from: give --viewer"
  gh run download "$run" -n adhoc-viewer-web -D "$W/viewer"
  VIEWER=$W/viewer/adhoc-viewer
fi

ready=$(sprite checkpoint list -s "$S" | awk '$NF == "ready" {print $1; exit}')
[ -n "$ready" ] || die "$S has no checkpoint commented ready: prepare.sh it first"
echo "== restoring $ready"
sprite restore -s "$S" "$ready"

cat > "$W/apply.sh" <<'EOF'
#!/bin/bash
# on the sprite: the new adhocdocs and viewer in place of the old
set -euo pipefail
OPT=/opt/adhocdocs
D=/tmp/demo-update
export PATH="$HOME/.local/bin:$PATH" UV_PYTHON_INSTALL_DIR="$OPT/python" UV_PROJECT_ENVIRONMENT="$OPT/venv"
rm -rf "$OPT/src.new"
mkdir "$OPT/src.new"
tar xzf "$D/src.tar.gz" -C "$OPT/src.new"
rm -rf "$OPT/src"
mv "$OPT/src.new" "$OPT/src"
(cd "$OPT/src" && uv sync --frozen --no-dev --python 3.14 -q)
install -m 755 "$D/adhoc-viewer" "$OPT/bin/adhoc-viewer"
# OpenCode's managed configuration, as setup.sh installs it
sudo rm -rf /etc/opencode
sudo cp -r "$OPT/src/container/opencode" /etc/opencode
sudo install -m 644 "$OPT/src/container/CLAUDE.md" /etc/opencode/CLAUDE.md
sudo chown -R root:root /etc/opencode
sudo chmod -R go-w,a+rX /etc/opencode
rm -rf "$D"
rm -f /srv/visit.json /srv/front.json
sprite-env services restart demo >/dev/null
sleep 2
tail -1 /.sprite/logs/services/demo.log
EOF
sprite exec -s "$S" --no-stdin -- mkdir -p /tmp/demo-update
sprite file push -p -s "$S" "$W/src.tar.gz" /tmp/demo-update/src.tar.gz
sprite file push -p -s "$S" "$VIEWER" /tmp/demo-update/adhoc-viewer
sprite file push -p -s "$S" "$W/apply.sh" /tmp/demo-update/apply.sh
echo "== updating"
sprite exec -s "$S" --no-stdin -- bash /tmp/demo-update/apply.sh
sprite checkpoint create -s "$S" --comment ready
# The restore cleared the sprite's network policy; the dispatcher sets it again
# when it makes the sprite ready (and before lending it).
if [ -n "${DEMO_DISPATCHER:-}" ] && [ -n "${DISPATCHER_ADMIN_TOKEN:-}" ]; then
  echo "== the dispatcher makes it ready"
  curl -fsS -X POST -H "Authorization: Bearer $DISPATCHER_ADMIN_TOKEN" "$DEMO_DISPATCHER/admin/reset/$S"
  echo
else
  echo "note: $S has no network policy until the dispatcher resets it:" >&2
  echo "      curl -X POST -H \"Authorization: Bearer \$ADMIN\" <dispatcher>/admin/reset/$S" >&2
  echo "      (or give DEMO_DISPATCHER and DISPATCHER_ADMIN_TOKEN to do it here)" >&2
fi
