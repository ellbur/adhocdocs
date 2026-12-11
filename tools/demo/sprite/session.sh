#!/bin/sh
# The demo's terminal: what container/adhoc-session does in a session
# container, on the sprite. Claude Code, started again if the visitor ends it.
# (serve.py sets the environment: the matter, its sockets, the key proxy.)
cd "$ADHOC_MATTER/workspace" || exit 1
idx update --background >/dev/null 2>&1 || true
agents="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/agents"
mkdir -p "$agents" 2>/dev/null && cp /etc/adhocdocs/agents/*.md "$agents/" 2>/dev/null || true
while :; do
  claude
  printf '\nClaude Code has ended. Press Enter to start it again.\n'
  read -r _ || exit 0
done
