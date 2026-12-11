#!/bin/sh
# The demo's agent: what container/adhoc-session does in an OpenCode session,
# on the sprite. The viewer reaches `opencode serve` through svc-opencode.sock
# beside its own socket, and shows its chat pane. (serve.py sets the
# environment, and runs the gateway OpenCode's model requests go to.)
cd "$ADHOC_MATTER/workspace" || exit 1
python -m adhocdocs.proxy relay-unix "$(dirname "$ADHOC_VIEW_SOCKET")/svc-opencode.sock" \
  "127.0.0.1:${ADHOC_OPENCODE_PORT:-4096}" 2>/dev/null &
idx update --background >/dev/null 2>&1 || true
exec opencode serve --hostname 127.0.0.1 --port "${ADHOC_OPENCODE_PORT:-4096}"
