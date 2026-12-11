# The demo's key proxy

The web demo gives each visitor a machine of their own, and a stranger
drives it, so the Anthropic API key can't go there. This proxy holds the
key. The dispatcher asks it for a *visit token*, and the visit's machine
uses that token in place of a key (`ANTHROPIC_API_KEY=<token>`,
`ANTHROPIC_BASE_URL=<this proxy>`).

What a token gets, and the rules, are at the top of
[`keyproxy.py`](keyproxy.py). In short:

- Only `POST /v1/messages` and `/v1/messages/count_tokens`.
- Only Sonnet 5.5, or Haiku 5.5 when a Haiku is asked for.
- No server tools, priority tier or fast mode.
- $2.50 and 30 minutes a visit by default.
- **At most $50 a month over every visit** (`KEYPROXY_MONTHLY_CAP`). This
  is counted from the usage the API reports, and kept in SQLite so a
  restart doesn't reset it.

Set a spending limit on the API key's workspace in the Claude Console as
well. The proxy's count is its own, and it can't see spending from
anything else using the key.

## Deploying on fly.io

```sh
cd tools/demo/keyproxy
fly apps create <name>                 # and put the name in fly.toml
fly volumes create keyproxy_data --size 1 --region ewr
fly secrets set ANTHROPIC_API_KEY=... KEYPROXY_ADMIN_TOKEN="$(openssl rand -hex 32)"
fly deploy --ha=false                  # one machine: SQLite is not shared
```

Keep the admin token for the dispatcher. To check the month:

```sh
curl -H "Authorization: Bearer $ADMIN" https://<name>.fly.dev/admin/status
```

Make a visit by hand (to try Claude Code against it):

```sh
curl -X POST -H "Authorization: Bearer $ADMIN" -d '{"budget": 2.5, "minutes": 30}' \
     https://<name>.fly.dev/admin/visits
```

## Running it locally

```sh
ANTHROPIC_API_KEY=... KEYPROXY_ADMIN_TOKEN=secret \
  python keyproxy.py --host 127.0.0.1 --port 8780 --db ./keyproxy.sqlite
```

Tests run against a stand-in for the API: `pytest tests/test_keyproxy.py`.
