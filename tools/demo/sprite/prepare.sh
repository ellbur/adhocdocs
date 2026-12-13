#!/bin/bash
# Makes SPRITE a demo machine and saves it as the checkpoint "ready", which
# every visit starts from (the dispatcher restores it after each visit).
#
#   tools/demo/sprite/prepare.sh SPRITE MATTER.tar.gz [--viewer PATH] [--opencode-version V]
#
# MATTER.tar.gz: tools/demo/build_matter.py OUT --seed --tar MATTER.tar.gz.
# --viewer: the browser-only viewer for Linux x86-64; by default the latest
# from CI on main (the Demo workflow's artifact "adhoc-viewer-web", via gh).
# A viewer built on a newer Linux than the sprite's won't start there.
#
# adhocdocs goes as this checkout's HEAD (git archive): commit first.
# Needs the sprite CLI, logged in (`sprite login`). Creates SPRITE if it
# doesn't exist. Takes a few minutes, most of it Python packages.
set -euo pipefail
die() { echo "prepare.sh: $*" >&2; exit 1; }
[ $# -ge 2 ] || die "usage: prepare.sh SPRITE MATTER.tar.gz [--viewer PATH] [--opencode-version V]"
S=$1 TAR=$2; shift 2
VIEWER="" OCV=""
while [ $# -gt 0 ]; do
  case $1 in
    --viewer) VIEWER=$2; shift 2 ;;
    --opencode-version) OCV=$2; shift 2 ;;
    *) die "unknown option $1" ;;
  esac
done
[ -f "$TAR" ] || die "no matter tarball at $TAR"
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

if ! sprite list | grep -qw -- "$S"; then
  sprite create --skip-console "$S"
fi
sprite exec -s "$S" --no-stdin -- mkdir -p /tmp/demo-setup
sprite file push -p -s "$S" "$W/src.tar.gz" /tmp/demo-setup/src.tar.gz
sprite file push -p -s "$S" "$VIEWER" /tmp/demo-setup/adhoc-viewer
sprite file push -p -s "$S" "$TAR" /tmp/demo-setup/demo.tar.gz
sprite file push -p -s "$S" "$REPO/tools/demo/sprite/setup.sh" /tmp/demo-setup/setup.sh
sprite exec -s "$S" --no-stdin ${OCV:+--env OPENCODE_VERSION=$OCV} -- bash /tmp/demo-setup/setup.sh
# The viewer asks for the visit's own token: the URL itself is public.
sprite config update -s "$S" --url-auth public
sprite checkpoint create -s "$S" --comment ready
sprite info -s "$S" | grep -i url || true
