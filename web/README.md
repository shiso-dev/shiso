# Browser client

React, strict TypeScript and Vite on Node 24. Run tooling in the dev container.
`node_modules` lives on a named Docker volume; `dist` stays on the repository mount.

The image gives fresh volumes to the dev user. Install and check from the repository root:

```powershell
docker compose -f deploy/dev/compose.yaml exec -T dev bash -c 'cd web && npm ci && npm run typecheck && npm run lint && npm run format:check && npm test && npm run build'
```

`npm run dev` watches production builds in `dist`; Django serves them at the same
origin with start data and CSP. Run `uv run python platform/manage.py runserver` in
another container terminal (`UV_PROJECT_ENVIRONMENT=/tmp/venv`). The asset base is
`/static/web/`. Routes are placeholders; product screens arrive after the view engine.

Production: run `npm ci && npm run build`, then
`SHISO_STATIC_COLLECTED=true uv run python platform/manage.py collectstatic --noinput`.
Ship `web/dist/index.html` and `dist/static`, and set `SHISO_STATIC_COLLECTED=true`
in the serving process. This selects compressed manifest storage; development and tests
use WhiteNoise finders without collectstatic. Never serve the raw index template as a
public static file.

Imports follow `api → lib → components → features`; features may use lower layers and
their own modules, never another feature. Root app and router files compose features.
`@/` resolves to `src/`. Generated `src/api/schema.d.ts` is excluded from ESLint,
Prettier and the size gate; hand-written API code is checked.

The API contract lives in `docs/api/openapi.json`. Run `npm run api:generate` after
regenerating that schema, and `npm run api:check` to check for drift. The typed
`createApiClient(csrfToken)` uses the current origin and the shell's CSRF token.

Unit tests use Vitest, Testing Library and axe-core in jsdom. jsdom cannot measure
layout or contrast; browser journeys use Python Playwright under pytest, not a Node e2e
runner. The dev image's Chromium version matches the direct Playwright pin in `uv.lock`.
