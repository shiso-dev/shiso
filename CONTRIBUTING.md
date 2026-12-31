# Contributing

Thanks for helping. Please open an issue before starting a large change, so we can agree on the approach.

## Before you send a change

Run these from the repository root, in the [dev container](docs/development.md#dev-container):

```bash
uv run pytest
uv run ruff check
uv run ruff format --check
uv run mypy platform/
PYTHONPATH=platform uv run lint-imports
```

For the web client, run `npm run build`, `npm test` and `npm run lint` in `web/`. For the Go agent, run `go test ./...` in `agent/`.

A change that fixes a bug or adds behaviour comes with a test. Do not weaken, skip or delete an existing test to make a change pass.

Some tests are locked: the files in `docs/evidence/locks/` list them with their checksums. CI fails when a locked test is changed, deleted or renamed; `python scripts/check_locked_tests.py` checks the same on your machine. If a locked test looks wrong, say why in an issue or in the pull request.

## Ownership and contributions

SHISO, its code and its name are owned by Umar Shahzad, its author and sole owner.

SHISO does not accept outside code contributions yet. Before it does, every contributor will sign a written copyright assignment agreement, so that SHISO keeps a single owner. Every commit must still carry a sign-off (`git commit -s`, which adds `Signed-off-by: Your Name <you@example.com>`): it certifies the Developer Certificate of Origin 1.1 (https://developercertificate.org). CI fails a pull request that has a commit without one.

## Pull requests

Keep each pull request to one purpose. The maintainers look after the test folders.

## Security problems

Do not report them here. See `SECURITY.md`.
