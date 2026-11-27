# Changelog

All notable changes are recorded here. Versions are calendar dates.

## [2026.11.26.1] — 2026-11-26

Failed runs are visible before CI finishes.

### Added (2026.11.26.1)

- `ci.failed`: how many of the counted runs failed or were cancelled. It
  can be above 0 while `state` is still `pending`, so consumers can show a
  failure without waiting for the other workflows.

## [2026.11.26] — 2026-11-26

Head-commit CI summary.

### Added (2026.11.26)

- Pull field `ci`: state and finish time of the newest Actions run of each
  workflow on `head_sha`, or null. Read through
  `GET /repos/{owner}/{repo}/actions/runs?head_sha=`; repositories without
  Actions (404) are remembered and not re-read.
- `action_run_success`, `action_run_failure` and `action_run_recover`
  webhooks refresh every open PR whose head is the run's commit. The system
  hook must subscribe to them.
- A resync re-reads `ci` only while it is null or `pending`. An
  `action_run_*` webhook that lands while a read is in flight is not undone
  by that read's older answer.
- Status counters `ci_fetches` and `ci_fetch_failures`.

## [2026.11.06] — 2026-11-06

Public OpenAPI document.

### Added (2026.11.06)

- `GET`/`HEAD /.well-known/openapi.json` serves the generated OpenAPI 3.1
  document without auth (`Cache-Control: public, max-age=300`); other
  methods answer 405.

## [2026.10.08.1] — 2026-10-08

Operational follow-up.

### Changed (2026.10.08.1)

- httpx per-request INFO logging is silenced; relay summaries remain.

## [2026.10.08] — 2026-10-08

First release.

### Added (2026.10.08)

- Initial relay: startup sync, system-webhook invalidation with a serial
  debounced refresher, 300 s resync, `/v1/pulls`, single-PR endpoint, SSE
  `/v1/events` with `<epoch>:<revision>` ids, `/v1/status`, `/healthz`.
