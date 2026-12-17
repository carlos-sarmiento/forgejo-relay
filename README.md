# forgejo-relay

In-memory relay of every open Forgejo pull request in a configured set of
owners, so consumers never poll Forgejo.
Each token-authenticated Forgejo API call writes the token's `access_token`
row; concurrent pollers serialized on that row and made merges take 5-16 s.

## How it works

- Startup: one full sync. Issue search finds repositories with open PRs, then
  one PR listing per repository and one review listing per open PR.
- A Forgejo **system webhook** posts PR, push and repository events to
  `http://forgejo-relay:8080/webhooks/forgejo` on the internal Docker network.
  Events only mark PRs dirty; a debounced, strictly serial refresher re-reads
  them from the API.
- A full resync every 300 s repairs anything a dropped delivery missed.
- Consumers read `GET /v1/pulls` and follow `GET /v1/events` (SSE). The
  contract is [docs/API.md](docs/API.md).
- Nothing is written to disk. A restart starts a new `epoch`.

## Configuration

One YAML file, read at startup from `FORGEJO_RELAY_CONFIG` (default
`/run/forgejo-relay/config.yaml`); [`config/config.example.yaml`](config/config.example.yaml)
is a starting point. Mount the file there, or let the image's
[kalip-init](https://github.com/carlos-sarmiento/kalip) fetch it from a Kalip
server (the public config plus a SOPS secrets overlay); without Kalip
settings kalip-init only logs a warning. A config change takes effect on
the next container restart.

| Key                              | Rule                                                 | File    |
| -------------------------------- | ---------------------------------------------------- | ------- |
| `schema_version`                 | must be `1`                                          | public  |
| `forgejo.api_base_url`           | http(s) URL (`http://forgejo:3000`)                  | public  |
| `forgejo.expected_username`      | login that owns the token (`ci-bot`)                 | public  |
| `forgejo.allowed_owners`         | owners to relay, case-insensitive unique             | public  |
| `forgejo.token`                  | read token: issue, repository, user scopes           | overlay |
| `webhook.secret`                 | HMAC secret of the system webhook, >= 32 characters  | overlay |
| `consumers.<label>.token_sha256` | `sha256:<hex>` of that consumer's bearer token       | overlay |

Unknown keys fail startup. Check a file with `forgejo-relay validate-config
PATH`. Exit codes of `serve`: 1 invalid config, 2 the token does not belong to
`expected_username` (or 401/403 on `/user`), 3 internal crash.

## Development

```bash
uv sync
uv run ruff check src tests scripts
uv run pytest tests -q
```

Image validation as an arbitrary uid:gid (local build, never pushed):

```bash
IMAGE=forgejo-relay:validate BUILD=1 HEALTH_PATH=/healthz DATA_DIR=/run/forgejo-relay \
  RUN_ARGS="--read-only --tmpfs /tmp --entrypoint forgejo-relay \
    -e FORGEJO_RELAY_CONFIG=/etc/validate/config.yaml \
    -v $PWD/tests/fixtures/validate-config.yaml:/etc/validate/config.yaml:ro" \
  CMD_ARGS=serve scripts/validate-arbitrary-uid.sh
```

Images are published from `main` as
`ghcr.io/carlos-sarmiento/forgejo-relay:latest` and `:<commit sha>`.
## Security

See [SECURITY.md](SECURITY.md).

## License

[AGPL-3.0-or-later](LICENSE).
