# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's private
vulnerability reporting:

<https://github.com/carlos-sarmiento/forgejo-relay/security/advisories/new>

Do not open a public issue for a vulnerability. Include the affected version
or commit, a description of the problem, and steps to reproduce it if you have
them. You will get an acknowledgement, and a fix will be published as a new
release.

## Deployment assumptions

The webhook endpoint accepts only deliveries signed with `webhook.secret`.
Consumers authenticate with bearer tokens whose SHA-256 is in
`consumers`. The Forgejo token needs read scopes only. Keep the relay on a
private network next to Forgejo.

## Supported versions

Only the latest commit on `main` and the most recent
`ghcr.io/carlos-sarmiento/forgejo-relay` image receive security fixes.
