# forgejo-relay consumer API

This is the consumer contract. Additive changes only; a
breaking change needs a new `/v2`.

Base URL `https://forgejo-relay.example.com`. All `/v1/*` endpoints require
`Authorization: Bearer <token>`; a missing or wrong token gets 401
`{"error":"unauthorized"}` with `WWW-Authenticate: Bearer`. There is no 403.
All JSON is UTF-8. All timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`.

## Pull object

Fields of a pull, in order. `body` appears only in the single-PR endpoint and
with `include=body`.

| Field                      | Type           | Source and transform                                                                                                                                                                                        |
| -------------------------- | -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `key`                      | string         | `f"{owner}/{repo}#{number}"`                                                                                                                                                                                |
| `owner`                    | string         | `base.repo.owner.login`                                                                                                                                                                                     |
| `repo`                     | string         | `base.repo.name`                                                                                                                                                                                            |
| `repo_full_name`           | string         | `base.repo.full_name`                                                                                                                                                                                       |
| `repo_id`                  | integer        | `base.repo.id`; if absent `base.repo_id`                                                                                                                                                                    |
| `repo_mirror`              | boolean        | `base.repo.mirror is True`                                                                                                                                                                                  |
| `repo_has_pull_requests`   | boolean        | `base.repo.has_pull_requests is True` (repo settings change emits no webhook; the next resync updates these two fields)                                                                                     |
| `number`                   | integer        | `number`                                                                                                                                                                                                    |
| `id`                       | integer        | `id`                                                                                                                                                                                                        |
| `state`                    | string         | always `"open"` (only open PRs are stored)                                                                                                                                                                  |
| `title`                    | string         | `title`                                                                                                                                                                                                     |
| `html_url`                 | string         | `html_url`                                                                                                                                                                                                  |
| `draft`                    | boolean        | `draft is True`                                                                                                                                                                                             |
| `author`                   | string or null | `user.login`; null if `user` is null                                                                                                                                                                        |
| `author_profile`           | object or null | `user` -> `{id, login, full_name, avatar_url, html_url}`; email never copied                                                                                                                                |
| `labels`                   | array          | `labels or []` -> `{id, name, color, exclusive}`; sorted by `(name, id)`                                                                                                                                    |
| `assignees`                | array          | `assignees or []` -> `{id, login}`; sorted by `login.casefold()`                                                                                                                                            |
| `requested_reviewers`      | array          | `requested_reviewers or []` -> `{id, login}`; sorted by `login.casefold()`                                                                                                                                  |
| `requested_reviewer_teams` | array          | `requested_reviewers_teams or []` -> `{id, name}`; sorted by `name.casefold()`                                                                                                                              |
| `reviews`                  | array          | review list minus `state == "PENDING"` -> `{id, user, team, state, commit_id, submitted_at, stale, dismissed, official}` with `user` = `{id, login}` or null, `team` = `{id, name}` or null; sorted by `id` |
| `head_branch`              | string         | `head.label`                                                                                                                                                                                                |
| `head_sha`                 | string or null | `head.sha`; `""` -> null                                                                                                                                                                                    |
| `head_repo_full_name`      | string or null | `head.repo.full_name` if `head.repo` else null                                                                                                                                                              |
| `base_branch`              | string         | `base.ref`                                                                                                                                                                                                  |
| `base_sha`                 | string or null | `base.sha`; `""` -> null                                                                                                                                                                                    |
| `merge_base`               | string or null | `merge_base`; `""` -> null                                                                                                                                                                                  |
| `mergeable`                | boolean        | `mergeable is True`                                                                                                                                                                                         |
| `created_at`               | string         | UTC `YYYY-MM-DDTHH:MM:SSZ`                                                                                                                                                                                  |
| `updated_at`               | string         | UTC `YYYY-MM-DDTHH:MM:SSZ`                                                                                                                                                                                  |
| `ci`                       | object \| null | Head-commit Actions summary (see below); null with no head, no run for it, or Actions disabled                                                                                                              |
| `body`                     | string         | `body or ""`; only where stated above                                                                                                                                                                       |

Label `color` is passed through as Forgejo returns it (6 hex characters).
`head_sha` is null only when Forgejo cannot resolve the head ref.

`ci` summarizes Forgejo Actions on `head_sha`:
`{"state": "pending"|"success"|"failure", "finished_at": string|null, "runs": int,
"failed": int}`.
Only the newest run of each workflow (by run id) counts. `state` is `pending`
while any of them is not done, else `failure` when any failed or was
cancelled, else `success` (skipped runs count as done). `finished_at` is the
latest `stopped` time once every counted run is done, else null. `failed`
counts the counted runs that failed or were cancelled; it can be above 0
while `state` is still `pending`. Commit
statuses from other systems are not included. An `action_run_*` webhook
refreshes it; a resync re-reads it only while it is null or `pending`, so a
missed delivery is repaired within one resync (300 s) only in those states.
A finished summary is never re-polled: if a workflow is re-run on the same
commit and its completion delivery is lost, `ci` keeps the earlier result
until the head changes. A failed read keeps the last known value.
Consumers ignore unknown
fields; the relay only adds fields, never renames or removes them, without a
new `/v2`.

## GET /v1/pulls

Response 200:

```json
{
  "epoch": "3f9c0a1b2c3d4e5f",
  "revision": 42,
  "synced_at": "2026-10-08T16:40:00Z",
  "last_webhook_at": "2026-10-08T16:43:12Z",
  "stale": false,
  "pulls": [{"key": "Initech/dashboard#28", "owner": "Initech", "repo": "dashboard", "number": 28, "...": "..."}]
}
```

`pulls` is sorted by `(repo_full_name.casefold(), number)`. The snapshot is
consistent at `revision`: it equals the fold of all events with revision
`<= revision` of this epoch. One response, no pagination.

Query parameters (exhaustive; anything else: 400
`{"error":"unknown_parameter","parameter":"<name>"}`):

| Parameter | Repeatable | Semantics                                                                    |
| --------- | ---------- | ---------------------------------------------------------------------------- |
| `owner`   | yes        | Keep pulls whose `owner` equals any value (case-insensitive)                 |
| `repo`    | yes        | Keep pulls whose `repo_full_name` equals any value (case-insensitive)        |
| `label`   | yes        | Keep pulls carrying ALL given label names (exact, case-sensitive)            |
| `draft`   | no         | `true` or `false`                                                            |
| `state`   | no         | Only `open` is accepted (no-op); any other value 400 `invalid_parameter`     |
| `include` | no         | Only `body`: add `body` to every pull                                        |

Different parameters combine with AND. Before ready: 503
`{"error":"not_ready"}`.

## GET /v1/pulls/{owner}/{repo}/{number}

200 `{"epoch", "revision", "pull"}` where `pull` includes `body`. Owner and
repo match case-insensitively. 404 `{"error":"not_found"}` when no open PR
with that key is held. 503 before ready.

## GET /v1/events (Server-Sent Events)

Request header `Last-Event-ID: <epoch>:<revision>` (optional). Decision table,
evaluated in order (`cur` = current revision, `r_min` = oldest revision in the
replay buffer, `r_min = cur + 1` when the buffer is empty):

| Condition                                                           | Server behavior                                                  |
| ------------------------------------------------------------------- | ---------------------------------------------------------------- |
| Not ready                                                           | 503 `{"error":"not_ready"}`                                      |
| Header absent                                                       | Stream live events with revision `> cur`                         |
| Header does not match `^[0-9a-f]{16}:(0\|[1-9][0-9]{0,15})$`        | Send `resync.required` (reason `invalid_last_event_id`), close   |
| Epoch differs from current epoch                                    | Send `resync.required` (reason `epoch_mismatch`), close          |
| `L == cur`                                                          | Stream live events                                               |
| `r_min - 1 <= L < cur`                                              | Replay events `> L`, then live                                   |
| Otherwise (`L > cur` or `L < r_min - 1`)                            | Send `resync.required` (reason `not_replayable`), close          |

Client protocol: (1) `GET /v1/pulls` -> `(epoch, revision)`; (2) open
`/v1/events` with `Last-Event-ID: <epoch>:<revision>`; (3) apply each event;
revisions are consecutive, so `revision != last + 1` is a gap: drop the
stream and go to (1); (4) on `resync.required` or epoch change go to (1);
(5) on disconnect reconnect with the last applied id. Keepalive comments
arrive at least every 15 s of silence.

## Event types (exhaustive)

Every stored event's `data` contains `type`, `epoch`, `revision`, `at` (UTC
time of emission) plus:

| Type               | Extra `data` fields                                                                                                                                                                                            |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pull.upserted`    | `change` (`created`/`updated`), `changed_fields` (sorted names; may include `body`), `cause`, `pull` (see Pull object)                                                                                         |
| `pull.removed`     | `key`, `owner`, `repo`, `repo_id`, `number`, `reason` (`merged`, `closed`, `not_found`, `repo_deleted`, `absent_in_resync`), `cause`                                                                           |
| `resync.completed` | `outcome` (`complete`/`partial`), `synced_at` (current value, may be unchanged for `partial`), `started_at`, `duration_ms`, `requests`, `pulls` (count), `upserted`, `removed`, `failed_repos`, `failed_pulls` |
| `resync.failed`    | `error` (`search_failed`/`unauthorized`/`pagination_cap_exceeded`), `started_at`, `duration_ms`, `requests`, `consecutive_failures`                                                                            |

`cause` = `{"source": "webhook"|"resync", "event_type": str|null,
"delivery": str|null}`.

Stream-control event (not stored, no `id:`, no revision):
`resync.required` with `data` `{"type", "epoch", "revision": cur, "reason"}`;
reasons `invalid_last_event_id`, `epoch_mismatch`, `not_replayable`,
`client_too_slow`. The server closes the stream right after it.

## GET /v1/status and GET /healthz

`/healthz` (no auth): 200 `{"status", "version", "epoch"}`.
`/v1/status`: 200 `{"status", "version", "epoch", "revision", "started_at",
"synced_at", "stale", "last_webhook_at", "consecutive_resync_failures",
"last_resync": <last resync.completed or resync.failed data or null>,
"pulls": <count>, "sse_clients": <count>, "counters": {...}}` with counters
`webhooks_accepted`, `webhooks_ignored`, `webhooks_rejected_signature`,
`webhooks_rejected_other`, `duplicate_deliveries`, `forgejo_requests`,
`forgejo_request_errors`, `refreshes`, `refresh_failures`,
`stale_observations`, `ci_fetches`, `ci_fetch_failures`,
`resync_repairs_total` (sum of `upserted + removed` over non-initial
resyncs).

## GET /.well-known/openapi.json

No auth. `GET` and `HEAD` on the exact path return 200 `application/json`
with the OpenAPI 3.1 document FastAPI generates for the routes above, and
`Cache-Control: public, max-age=300`. Other methods answer 405. There are no
`/docs`, `/redoc` or `/openapi.json` routes.
