# Changelog

All notable changes are recorded here. Versions are calendar dates.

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
