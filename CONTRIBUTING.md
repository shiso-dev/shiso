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

## Sign-off and licence grant

Every commit must carry a sign-off. Add it with `git commit -s`; it appends a `Signed-off-by: Your Name <you@example.com>` line with your own name and email. CI fails a pull request that has a commit without one.

By signing off a commit you agree to the Developer Certificate of Origin 1.1 (https://developercertificate.org), and also to this:

- You license your contribution under the licence the project uses for that file when you contribute it.
- You also grant the project maintainer a perpetual, worldwide, non-exclusive, royalty-free, irrevocable licence to use, modify, sublicense and distribute your contribution under any other licence the maintainer chooses, including a different open source licence and the maintainer's commercial licences. This lets the project change its licence later. You keep the copyright in your contribution.
- You have the right to grant these licences: the work is yours, or you have your employer's permission.

## Pull requests

Keep each pull request to one purpose. Changes to test folders need review from a code owner.

## Security problems

Do not report them here. See `SECURITY.md`.
