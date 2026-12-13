# The demo's dispatcher

The web demo's front page. Each visitor gets a sprite of their own from a
pool (see [the sprites](../sprite/README.md)), with a token from the
[key proxy](../keyproxy/README.md) in place of an API key.

- **Start the demo:** the dispatcher takes a ready sprite, asks the key proxy
  for a visit (30 minutes, $2.50), writes the visit's file into the sprite,
  waits for its viewer to answer, and sends the visitor there.
- **Coming back:** a cookie takes the visitor back to their visit while it
  lasts. Each address gets 3 visits a day.
- **The end of a visit:** after its time, or after 5 minutes with no
  connection to its sprite (a sprite goes to sleep about 30 s after its
  last connection closes, so a closed tab shows). The dispatcher:
  - revokes the token;
  - restores the sprite to its newest `ready` checkpoint;
  - deletes the "pre-restore" checkpoint the restore left;
  - sets the network policy again, so only the key proxy is reachable;
  - points the sprite's waiting page back at the front page.
- **When it's full:** with every sprite lent, the page says when the next
  one is free. When the key proxy's month can't cover a visit, the page
  says the demo is resting until next month.
- **Something fails:** a sprite whose restore fails is left out of the pool
  and tried again every 5 minutes. `/admin/status` shows it with its error.

State is in SQLite, so a restart keeps the visits that are going on.
Addresses are kept only as a keyed hash, to count their visits. Standard
library only, like the key proxy.

## The Sprites token

The dispatcher needs a Sprites API token that can act on the pool's sprites:
read, write files (`fs`), list and delete checkpoints, restore, and set the
network policy (`update`). It doesn't need to create, destroy or run
commands on sprites. `sprite token attenuate` narrows a token offline, for
example to sprites named `adhocdocs-demo-`:

```sh
sprite token attenuate - --name-prefix adhocdocs-demo- --ttl 8760h \
    --sprite '*=read,fs,checkpoint,restore,update' < parent-token
```

A narrowed token dies with its parent.

## Deploying on fly.io

```sh
cd tools/demo/dispatcher
fly apps create adhocdocs-demo         # and put the name in fly.toml
fly volumes create dispatcher_data --size 1 --region iad
# on stdin, so they're in no command line:
fly secrets import --stage <<'EOF'
SPRITES_TOKEN=...
KEYPROXY_ADMIN_TOKEN=...
DISPATCHER_ADMIN_TOKEN=...
EOF
fly deploy --ha=false                  # one machine, always on: it ends visits on time
```

`fly.toml` names the pool (`DEMO_POOL`), the key proxy and the front page's
own URL. To add a sprite, prepare it (`tools/demo/sprite/prepare.sh`), add
it to `DEMO_POOL` and deploy. The dispatcher makes it ready when it starts.

```sh
curl -H "Authorization: Bearer $ADMIN" https://adhocdocs-demo.fly.dev/admin/status
curl -X POST -H "Authorization: Bearer $ADMIN" https://adhocdocs-demo.fly.dev/admin/reset/adhocdocs-demo-1
```

Tests run against a stand-in for both the Sprites API and the key proxy:
`pytest tests/test_dispatcher.py`.
