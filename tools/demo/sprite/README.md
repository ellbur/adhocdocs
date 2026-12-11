# The demo's sprites

Each visitor to the web demo gets a [sprite](https://docs.fly.io/sprites/)
of their own. A sprite is a Linux VM with a public URL, and it can return to
a saved checkpoint. A sprite can't run the session container, so the sprite
itself is the sandbox. It holds what a session container would (adhocdocs,
the embedding model, Claude Code and its managed settings), plus the demo
matter and the browser-only viewer.

Neither Claude Code nor the viewer's agents get a real API key. They use
the visit's token from the [key proxy](../keyproxy/README.md)
(`ANTHROPIC_BASE_URL` and `ANTHROPIC_API_KEY`), which allows Sonnet only,
within the visit's budget and the month's cap.

| File | What it does |
|---|---|
| `setup.sh` | Runs on a fresh sprite, once: installs everything and the `demo` service. |
| `serve.py` | The `demo` service on :8080. Until a visit is given, it answers "getting ready". Then it starts the session: the matter's annotation and audit APIs, and the viewer with Claude Code in its terminal. |
| `session.sh` | The terminal's command: Claude Code in the matter's workspace, started again if the visitor ends it. |
| `prepare.sh` | Run from your machine: makes a sprite with `setup.sh`, makes its URL public, and saves the checkpoint `ready`. |
| `visit.sh` | Run from your machine: starts a visit on a prepared sprite by hand, as the dispatcher will, and prints the link. |

## By hand

```sh
# the matter, seeded (spends a dollar or two of API credit)
uv run python tools/demo/build_matter.py /tmp/demo --seed --tar /tmp/demo.tar.gz

# a sprite, made ready (the viewer: CI's latest build on main, or --viewer PATH)
tools/demo/sprite/prepare.sh demo-1 /tmp/demo.tar.gz

# a visit: prints https://demo-1-….sprites.app/?token=…
KEYPROXY_ADMIN_TOKEN=… tools/demo/sprite/visit.sh demo-1 https://<keyproxy>.fly.dev

# afterwards, ready for the next visitor
sprite checkpoint list -s demo-1
sprite restore -s demo-1 <the ready checkpoint>
```

## A visit, from the sprite's side

1. The dispatcher restores the sprite to `ready`. The `demo` service starts
   (services start again after a restore or a cold wake), finds no visit,
   and answers "getting ready".
2. The dispatcher writes `/srv/visit.json`, with the visit's token from the
   key proxy, the proxy's URL, the link's own token, the minutes and the
   budget.
3. `serve.py` sees the file and starts the session. The viewer serves
   `https://<sprite>/?token=<the link's token>`. The first visit with it
   sets a cookie, and nothing is answered without one.
4. When the visit ends, the key proxy refuses its token, and the dispatcher
   restores `ready`. Nothing the visitor did is kept.

The sprite's network can be limited to the key proxy once it is set up.
That's a network policy, set through the sprites API (step 5's dispatcher):
`{"rules": [{"domain": "<keyproxy host>", "action": "allow"}]}`.
