#!/bin/bash
# Makes a fresh sprite into a demo machine, once; prepare.sh then saves it
# as the "ready" checkpoint every visit starts from. Runs on the sprite, as
# its own user (with sudo), with these in $1 (default /tmp/demo-setup):
#
#   src.tar.gz     adhocdocs (git archive of this checkout)
#   adhoc-viewer   the viewer built for the browser only (CI: viewer-web)
#   demo.tar.gz    the demo matter (tools/demo/build_matter.py --seed --tar)
#
# What it makes, as a session container has it (container/Containerfile),
# but with no container: the sprite is the sandbox.
#
#   /opt/adhocdocs/src     adhocdocs, in a uv environment (Python 3.14)
#   /opt/adhocdocs/models  the embedding model (nothing is fetched later)
#   /opt/adhocdocs/bin     the viewer
#   /srv/demo              the demo matter (the viewer names it after its directory),
#   /matter                a link to it (the paths Claude's instructions name)
#   /etc/opencode          OpenCode's managed configuration, audit plugin and CLAUDE.md
#   ~/.opencode/bin        OpenCode ($OPENCODE_VERSION, else the latest)
#   the "demo" service     serve.py on :8080 (sprite-env services)
set -euo pipefail
D=${1:-/tmp/demo-setup}
OPT=/opt/adhocdocs
ME=$(id -un)
export PATH="$HOME/.local/bin:$PATH"

say() { printf '\n== %s\n' "$*"; }

say "system packages"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  ripgrep jq curl ca-certificates less procps libfontconfig1 libfreetype6 fonts-dejavu-core >/dev/null

say "uv"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh

say "adhocdocs"
sudo rm -rf "$OPT" /matter /srv/demo
sudo mkdir -p "$OPT/src" "$OPT/bin" "$OPT/models" /srv/demo
sudo chown -R "$ME:" "$OPT" /srv
sudo ln -s /srv/demo /matter
tar xzf "$D/src.tar.gz" -C "$OPT/src"
export UV_PYTHON_INSTALL_DIR="$OPT/python" UV_PROJECT_ENVIRONMENT="$OPT/venv"
(cd "$OPT/src" && uv sync --frozen --no-dev --python 3.14 -q)
for t in adhoc idx search layers text list ann page view analyze produce work raw interp graph meta; do
  sudo ln -sf "$OPT/venv/bin/$t" "/usr/local/bin/$t"
done

say "the embedding model"
ADHOC_MODELS="$OPT/models" "$OPT/venv/bin/python" -c '
from adhocdocs.index.semantic import MODEL, model_hash
from fastembed import TextEmbedding
import os
TextEmbedding(MODEL, cache_dir=os.environ["ADHOC_MODELS"])
print(MODEL, model_hash())'

say "the viewer"
install -m 755 "$D/adhoc-viewer" "$OPT/bin/adhoc-viewer"
"$OPT/bin/adhoc-viewer" --help | head -1 || true

say "OpenCode ${OPENCODE_VERSION:-(latest)}"
curl -fsSL https://opencode.ai/v2/install -o /tmp/install-opencode.sh
bash /tmp/install-opencode.sh ${OPENCODE_VERSION:+--version "$OPENCODE_VERSION"}
rm -f /tmp/install-opencode.sh
"$HOME/.opencode/bin/opencode" --version

say "OpenCode's managed configuration, as in a session (root's, read-only)"
sudo rm -rf /etc/opencode
sudo cp -r "$OPT/src/container/opencode" /etc/opencode
sudo install -m 644 "$OPT/src/container/CLAUDE.md" /etc/opencode/CLAUDE.md
sudo chown -R root:root /etc/opencode
sudo chmod -R go-w,a+rX /etc/opencode

say "the matter"
tar xzf "$D/demo.tar.gz" -C /srv/demo --strip-components=1
ADHOC_MODELS="$OPT/models" adhoc --matter /matter status >/dev/null 2>&1 || true
du -sh /srv/demo

say "the service"
cat > "$OPT/bin/demo-serve" <<EOF
#!/bin/sh
export PATH="$OPT/venv/bin:$HOME/.opencode/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
export ADHOC_MODELS="$OPT/models" ADHOC_VIEWER_BIN="$OPT/bin/adhoc-viewer"
exec "$OPT/venv/bin/python" "$OPT/src/tools/demo/sprite/serve.py"
EOF
chmod 755 "$OPT/bin/demo-serve"
rm -f /srv/visit.json
if command -v sprite-env >/dev/null; then
  sprite-env services delete demo >/dev/null 2>&1 || true
  sprite-env services create demo --cmd "$OPT/bin/demo-serve" --http-port 8080 --no-stream
else
  echo "(no sprite-env: run $OPT/bin/demo-serve yourself)"
fi

rm -rf "$D"
say "ready"
