## What this changes and why

<!-- One purpose per pull request. Link the issue it belongs to. -->

## Checks

- [ ] A bug fix or new behaviour comes with a test, and no existing test was weakened, skipped or deleted.
- [ ] `uv run pytest`, `ruff check`, `ruff format --check`, `mypy platform/` and `lint-imports` pass.
- [ ] For web changes: `npm run build`, `npm test` and `npm run lint` pass in `web/`.
- [ ] For agent changes: `go test ./...` passes in `agent/`.
- [ ] Every commit has a `Signed-off-by:` line (`git commit -s`).
- [ ] No secrets, personal data or customer data in the code, tests or screenshots.
