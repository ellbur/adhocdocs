# The demo's dispatcher

The web demo's front door. There is no intro page: opening it starts a
visit (the page posts to `/start` at once, so a link preview or a crawler,
which only GETs, doesn't take a machine). Each visitor gets a sprite of their own from a
pool (see [the sprites](../sprite/README.md)), with a token from the
[key proxy](../keyproxy/README.md) in place of an API key.

- **Start the demo:** the dispatcher takes a ready sprite, asks the key proxy
  for a visit (30 minutes, $2.50), writes the visit's file into the sprite,
  and sends the visitor there, where the sprite's "getting ready" page waits
  for the viewer.
- **Coming back:** a cookie takes the visitor back to their visit while it
  lasts. Each address gets 10 visits a week; a visit that never asked
  Claude anything (the key proxy says it spent nothing) doesn't count.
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
commands on sprites. Make it with flyctl, which names it in the Sprites
dashboard (revoking it there revokes it) and prints it bare:

```sh
fly tokens create sprites -o personal --name "adhocdocs demo dispatcher" \
    --name-prefix adhocdocs-demo- --sprite 'adhocdocs-demo-1=read,fs,checkpoint,restore,update' \
    --expiry 8760h
```

The narrowing flags (`--name-prefix`, `--sprite`, even `--expiry`) need an
organization that issues Sprites 2 tokens. One still on Sprites 1 refuses
them, and only an unrestricted token can be made: it can act on every sprite
in the organization, though not on its Fly apps. That's what the demo has
now ("adhocdocs demo dispatcher", in the Sprites dashboard). Once the
organization moves to Sprites 2, make a narrowed one in its place.

What doesn't work, so it needn't be tried again:

- A Fly org token (`fly tokens create org`) is refused by the Sprites API,
  and `sprite token attenuate` won't take it (it carries a discharge).
- `POST /v1/tokens` with the sprite CLI's own login makes an opaque root
  token, which can't be narrowed either.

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
DEMO_PROXY_TOKEN=...                   # shared with the owenhealy.com Worker
EOF
fly deploy --ha=false                  # one machine, always on: it ends visits on time
```

`fly.toml` names the pool (`DEMO_POOL`), the key proxy and the front page's
own URL: https://owenhealy.com/adhocdocs/demo/, where a Cloudflare Worker
(in the owenhealy.com site's repository) forwards to this app. It sends the
visitor's address in `X-Demo-Client-IP` and `DEMO_PROXY_TOKEN` in
`X-Demo-Proxy`; the dispatcher believes the address only with the token, and
sends a visitor who comes to `/` here directly to the front page's URL. Its
pages link relatively, so the path doesn't matter to it. `/admin` is
reached only here, at adhocdocs-demo.fly.dev. To add a sprite, prepare it (`tools/demo/sprite/prepare.sh`), add
it to `DEMO_POOL` and deploy. The dispatcher makes it ready when it starts.

```sh
curl -H "Authorization: Bearer $ADMIN" https://adhocdocs-demo.fly.dev/admin/status
curl -X POST -H "Authorization: Bearer $ADMIN" https://adhocdocs-demo.fly.dev/admin/reset/adhocdocs-demo-1
```

Tests run against a stand-in for both the Sprites API and the key proxy:
`pytest tests/test_dispatcher.py`.
