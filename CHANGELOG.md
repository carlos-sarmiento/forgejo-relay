# Changelog

All notable changes are recorded here. Versions are calendar dates.

## [2026.10.08] — 2026-10-08

First release.

### Added (2026.10.08)

- Initial relay: startup sync, system-webhook invalidation with a serial
  debounced refresher, 300 s resync, `/v1/pulls`, single-PR endpoint, SSE
  `/v1/events` with `<epoch>:<revision>` ids, `/v1/status`, `/healthz`.
