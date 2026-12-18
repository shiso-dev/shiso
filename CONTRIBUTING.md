# Contributing

Thanks for helping. Please open an issue before starting a large change, so we can agree on the approach.

## Before you send a change

Run these from the repository root (see the README for the dev container):

```bash
uv run pytest
uv run ruff check
uv run ruff format --check
uv run mypy platform/
PYTHONPATH=platform uv run lint-imports
```

For the web client, run `npm run build`, `npm test` and `npm run lint` in `web/`. For the Go agent, run `go test ./...` in `agent/`.

A change that fixes a bug or adds behaviour comes with a test. Do not weaken, skip or delete an existing test to make a change pass.

## Sign-off

Every commit must carry a sign-off (the Developer Certificate of Origin, https://developercertificate.org). Add it with `git commit -s`; it appends a `Signed-off-by:` line with your own name and email.

## Pull requests

Keep each pull request to one purpose. Changes to test folders need review from a code owner.

## Security problems

Do not report them here. See `SECURITY.md`.
