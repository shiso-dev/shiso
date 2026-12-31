# Third-party components

Components used by the dev environment and application, locked in `uv.lock` and
`web/package-lock.json`. Fonts and their licences are vendored; images, tools and packages
are pulled at build/run time.

| component | version | license | source URL | use |
|---|---|---|---|---|
| PostgreSQL (server, `postgres` image) | 16.15 | PostgreSQL License | https://www.postgresql.org/ | Application database and Temporal persistence/visibility store |
| PostgreSQL client (`postgresql-client-16`, PGDG apt) | 16.15-1.pgdg12+2 | PostgreSQL License | https://www.postgresql.org/ | `psql` inside the dev container |
| PostgreSQL client (`postgresql-client-16`, PGDG apt, production image) | 16.16-1.pgdg12+1 | PostgreSQL License | https://www.postgresql.org/ | `pg_dump` for the backup before a change (runtime); the repository's key is pinned by checksum |
| Git (Debian `git`, production image) | bookworm's | GPL-2.0-only | https://git-scm.com/ | A program of its own, run by the Git service; not linked (runtime) |
| OpenSSH client (Debian `openssh-client`, production image) | bookworm's | BSD-style (OpenSSH) | https://www.openssh.com/ | A program of its own, used by the Git service (runtime) |
| Python, Debian and Node.js in the production image | as in the rows below | as in the rows below | https://hub.docker.com/_/python and https://nodejs.org/ | Base image by digest and Node tarball by checksum (runtime; Node builds an add-on's browser bundle) |
| uv (`ghcr.io/astral-sh/uv` image) | 0.13.4 | MIT OR Apache-2.0 | https://github.com/astral-sh/uv | Build stage of the production image only; not in the image |
| BuildKit (`moby/buildkit` image) | 0.35.1 | Apache-2.0 | https://github.com/moby/buildkit | Builds a release's image and its list of contents; pinned by digest, not distributed |
| BuildKit Syft scanner (`docker/buildkit-syft-scanner` image) | stable-1 | Apache-2.0 | https://github.com/docker/buildkit-syft-scanner | Makes a release's list of contents (SPDX); pinned by digest, not distributed |
| Temporal server (`temporalio/server`) | 1.32.1 | MIT | https://github.com/temporalio/temporal | Workflow engine |
| Temporal admin-tools (`temporalio/admin-tools`: `temporal` CLI 1.9.1, `temporal-sql-tool`) | 1.32.1 | MIT | https://github.com/temporalio/temporal and https://github.com/temporalio/cli | Schema setup and namespace creation |
| Docker Engine in Docker (`docker` image, `dind` tag) | 29.8.1 | Apache-2.0 | https://github.com/docker-library/docker and https://github.com/moby/moby | Fixture Docker daemon for the helper probes (A6; dev only, privileged) |
| BusyBox (`busybox` image) | 1.37 | GPL-2.0-only | https://busybox.net/ | Test container started inside the sidecar (A6 acceptance); pulled at run time, not distributed |
| Python (`python` image, slim-bookworm) | 3.12.16 | PSF License 2.0 | https://www.python.org/ | Dev container base image and platform runtime |
| Debian GNU/Linux (bookworm, inside Python image) | 12 | Various (mostly GPL/LGPL/MIT/BSD) | https://www.debian.org/ | Dev container OS |
| Go | 1.27.5 | BSD-3-Clause | https://go.dev/ | Agent toolchain (dev container) |
| Node.js | 24.22.0 (LTS "Krypton") | MIT (with bundled third-party licenses) | https://nodejs.org/ | Web client toolchain (dev container) |
| uv | 0.13.4 | MIT OR Apache-2.0 | https://github.com/astral-sh/uv | Python dependency management |
| rclone | 1.76.1 | MIT | https://github.com/rclone/rclone | Carries backups to and from their storage (decision 0184); a program of its own, started for one command (runtime). Pinned by checksum where it is installed |
| restic | 0.20.0 | BSD-2-Clause | https://github.com/restic/restic | Makes and reads the stores of backups on a server. Not part of a release: SHISO downloads it from `https://github.com/restic/restic/releases`, pinned by checksum in `platform/fleet/agents/tools.py`, and serves it to the agents |
| SeaweedFS (`chrislusf/seaweedfs` image) | 4.59 | Apache-2.0 | https://github.com/seaweedfs/seaweedfs | Storage server with object lock for the CI job `storage`; pulled there, not distributed |
| Django | 5.2.18 | BSD-3-Clause | https://www.djangoproject.com/ | Platform web framework (runtime) |
| psycopg + psycopg-binary | 3.3.6 | LGPL-3.0-only | https://psycopg.org/ | PostgreSQL driver for Django (runtime); the binary wheel bundles libpq (PostgreSQL License) |
| psycopg-pool (`psycopg[pool]`) | 3.3.4 | LGPL-3.0-only | https://pypi.org/project/psycopg-pool/3.3.4/ | Bounded PostgreSQL connection pool for the web process (runtime) |
| gunicorn | 27.0.1 | MIT | https://pypi.org/project/gunicorn/27.0.1/ | Production WSGI server for the web process (runtime) |
| uvicorn | 0.58.0 | BSD-3-Clause | https://pypi.org/project/uvicorn/0.58.0/ | ASGI server for the async process that holds agents' long polls (runtime); pulls h11 0.16.0 (MIT) |
| temporalio (Temporal Python SDK) | 1.34.0 | MIT | https://github.com/temporalio/sdk-python | Temporal client for the readiness check; workflows from M02 (runtime) |
| djangorestframework | 3.18.3 | BSD-3-Clause | https://www.django-rest-framework.org/ | JSON API for invitations and grants (runtime) |
| django-allauth (`django-allauth[mfa]`) | 65.20.1 | MIT | https://allauth.org/ | Login by username, TOTP and recovery codes (`allauth.account`, `allauth.mfa`); no social accounts or OIDC yet (M16). The `mfa` extra adds the three rows below |
| qrcode | 8.2 | BSD-3-Clause | https://github.com/lincolnloop/python-qrcode | QR code for TOTP enrolment (runtime, via allauth `mfa` extra) |
| fido2 | 2.2.1 | BSD-2-Clause (also Apache-2.0 / MPL-2.0) | https://github.com/Yubico/python-fido2 | WebAuthn support imported by `allauth.mfa`; WebAuthn is not enabled (runtime, via allauth `mfa` extra) |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography | Dependency of fido2 (runtime, via allauth `mfa` extra); allauth does not use it to encrypt TOTP secrets by default |
| pytest | 9.1.1 | MIT | https://docs.pytest.org/ | Test runner (dev only) |
| pytest-django | 4.14.0 | BSD-3-Clause | https://github.com/pytest-dev/pytest-django | Django integration for pytest (dev only) |
| pytest-xdist | 3.8.0 | MIT | https://pypi.org/project/pytest-xdist/3.8.0/ | Parallel test workers (dev only); pulls execnet 2.1.2 (MIT) |
| ruff | 0.17.1 | MIT | https://docs.astral.sh/ruff | Linter and formatter (dev only) |
| mypy | 2.4.0 | MIT | https://www.mypy-lang.org/ | Static type checker (dev only) |
| django-stubs | 6.1.2 | MIT | https://github.com/typeddjango/django-stubs | Django type stubs and mypy plugin (dev only) |
| djangorestframework-stubs | 3.18.1 | MIT | https://github.com/typeddjango/djangorestframework-stubs | DRF type stubs for mypy (dev only) |
| import-linter | 2.15 | BSD-2-Clause | https://github.com/seddonym/import-linter | Import layer and forbidden-import contracts (`lint-imports`, CI `lint` job; dev only) |
| grimp | 3.17 | BSD-2-Clause | https://github.com/python-grimp/grimp | Import graph builder used by import-linter (dev only, via import-linter) |
| click | 8.5.0 | BSD-3-Clause | https://github.com/pallets/click | Command line of import-linter (dev only, via import-linter) |
| rich | 15.0.0 | MIT | https://github.com/Textualize/rich | Console output of import-linter (dev only, via import-linter) |
| markdown-it-py, mdurl | 4.2.0, 0.1.2 | MIT | https://github.com/executablebooks/markdown-it-py | Dependencies of rich (dev only, via import-linter) |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema | Validates agent request bodies and issued task envelopes against `docs/protocol/schemas/` (A3, runtime; also the protocol contract test) |
| jsonschema-specifications, referencing, rpds-py, attrs | 2025.9.1, 0.37.0, 2026.9.1, 26.1.0 | MIT | https://github.com/python-jsonschema/referencing and https://github.com/python-attrs/attrs | Dependencies of jsonschema (runtime, via jsonschema) |
| lxml | 6.1.3 | BSD-3-Clause | https://github.com/lxml/lxml | Reads the XML view, menu and action files of modules, with full XPath and line numbers in errors (runtime; decision 0161) |
| Temporal CLI (`temporal server start-dev`, v1.9.1, bundles server 1.32.0) | 1.9.1 | MIT | https://github.com/temporalio/cli | CI only: Temporal dev server for the integration tests |
| gitleaks | 8.30.1 | MIT | https://github.com/gitleaks/gitleaks | CI only: secret scan over the full git history |
| pytest-cov | 7.0.0 | MIT | https://pypi.org/project/pytest-cov/7.0.0/ | CI only: coverage of the test shards |
| coverage | 7.18.0 | Apache-2.0 | https://pypi.org/project/coverage/7.18.0/ | CI only: coverage data and report |
| staticcheck (`honnef.co/go/tools`) | v0.8.2 | MIT | https://github.com/dominikh/go-tools | CI only: static checks of the Go agent; not linked into it |
| actions/checkout, astral-sh/setup-uv (GitHub Actions) | 7.0.1, 10.3.0 | MIT | https://github.com/actions/checkout and https://github.com/astral-sh/setup-uv | CI only: pinned by commit SHA in `.github/workflows/ci.yml` |
| actions/setup-go (GitHub Action) | 7.0.0 | MIT | https://github.com/actions/setup-go | CI only: installs Go 1.27.5 for the `agent` job; pinned by commit SHA in `.github/workflows/ci.yml` |
| go.etcd.io/bbolt | v1.5.0 | MIT | https://github.com/etcd-io/bbolt | The agent's task journal (A5, decision 0020); statically linked, no cgo |
| github.com/shirou/gopsutil/v4 | v4.26.9 | BSD-3-Clause | https://github.com/shirou/gopsutil | `host.facts` observation: OS release, kernel, CPU, memory, disks (A5); statically linked, no cgo |
| github.com/tklauser/go-sysconf | v0.4.0 | BSD-3-Clause | https://github.com/tklauser/go-sysconf | Compiled into the agent by gopsutil on Linux |
| github.com/tklauser/numcpus | v0.12.0 | Apache-2.0 | https://github.com/tklauser/numcpus | Compiled into the agent by gopsutil on Linux |
| golang.org/x/sys | v0.48.0 | BSD-3-Clause | https://cs.opensource.google/go/x/sys | Compiled into the agent by bbolt and gopsutil |
| Other Go modules in `agent/go.sum` | n/a | n/a | n/a | Named by the module graph (gopsutil's Windows/macOS dependencies, bbolt's test tooling) but not compiled into the linux/amd64 build. `scripts/check_go_licenses.py` (CI `agent` job) checks the modules `go list -deps` reports for that build and fails on one without a row here or with a license outside the allowlist |
| IBM Plex Sans (latin subset, weights 400, 500 and 600: `ibm-plex-sans-latin-{400,500,600}-normal.woff2`) | 5.3.0 (the `@fontsource/ibm-plex-sans` build; the files only, not the package) | OFL-1.1 | https://github.com/IBM/plex | Interface typeface (decision 0130); licence alongside it in `web/src/tokens/fonts/ibm-plex-sans-OFL.txt` |
| IBM Plex Mono (latin subset, weights 400 and 500: `ibm-plex-mono-latin-{400,500}-normal.woff2`) | 5.3.0 (the `@fontsource/ibm-plex-mono` build; the files only, not the package) | OFL-1.1 | https://github.com/IBM/plex | Technical names (decision 0130); licence alongside it in `web/src/tokens/fonts/ibm-plex-mono-OFL.txt` |
| whitenoise | 6.12.0 | MIT | https://pypi.org/project/whitenoise/6.12.0/ | Same-origin built assets (runtime) |
| drf-spectacular | 0.30.0 | BSD-3-Clause | https://pypi.org/project/drf-spectacular/0.30.0/ | Generated OpenAPI contract (runtime) |
| pytest-playwright | 0.10.0 | Apache-2.0 | https://pypi.org/project/pytest-playwright/0.10.0/ | Browser tests under pytest (dev) |
| playwright | 1.64.1 | Apache-2.0 | https://pypi.org/project/playwright/1.64.1/ | Pinned directly so Python and dev-image Chromium always match (dev) |
| playwright + playwright-core (npm browser installer) | 1.64.1 | Apache-2.0 | https://registry.npmjs.org/playwright/1.64.1 | Dev-image build only: installs Chromium with the same release as Python, using the image's existing Node instead of a second Python driver; installer removed with npm cache |
| text-unidecode | 1.3 | Artistic License (chosen upstream alternative) | https://pypi.org/project/text-unidecode/1.3/ | pytest-playwright → python-slugify dependency (dev only); preserve the unmodified standard package and its notices |
| actions/setup-node | 6.5.0 | MIT | https://github.com/actions/setup-node | Node 24 in CI, pinned to the v6.5.0 commit in the workflow |

## Browser dependencies

Verified against each version's own npm registry metadata on 28 October 2026.
Exact direct versions live in `web/package.json`; every resolved package is checked from
the v3 lockfile, including optional packages for other platforms.

| component | version | license | source URL | use |
|---|---|---|---|---|
| react | 19.3.1 | MIT | https://registry.npmjs.org/react/19.3.1 | UI runtime |
| react-dom | 19.3.1 | MIT | https://registry.npmjs.org/react-dom/19.3.1 | Browser rendering |
| react-aria-components | 1.22.1 | Apache-2.0 | https://registry.npmjs.org/react-aria-components/1.22.1 | Accessible behaviour |
| @tanstack/react-query | 5.105.0 | MIT | https://registry.npmjs.org/@tanstack/react-query/5.105.0 | Memory-only data layer |
| @tanstack/react-router | 1.170.46 | MIT | https://registry.npmjs.org/@tanstack/react-router/1.170.46 | Routing and intent preloading |
| openapi-fetch | 0.17.0 | MIT | https://registry.npmjs.org/openapi-fetch/0.17.0 | Typed same-origin API client |
| lucide-react | 1.67.0 | ISC | https://registry.npmjs.org/lucide-react/1.67.0 | Interface icons, bundled locally (decision 0130) |
| vite | 8.3.5 | MIT | https://registry.npmjs.org/vite/8.3.5 | Build tool (dev) |
| @vitejs/plugin-react | 6.1.2 | MIT | https://registry.npmjs.org/@vitejs/plugin-react/6.1.2 | React build integration (dev) |
| typescript | 5.9.3 | Apache-2.0 | https://registry.npmjs.org/typescript/5.9.3 | Strict types; latest 5.x satisfies the API generator's peer range (dev) |
| openapi-typescript | 7.13.0 | MIT | https://registry.npmjs.org/openapi-typescript/7.13.0 | API type generation (dev) |
| eslint | 10.13.0 | MIT | https://registry.npmjs.org/eslint/10.13.0 | Lint and import layers (dev) |
| typescript-eslint | 8.72.1 | MIT | https://registry.npmjs.org/typescript-eslint/8.72.1 | TypeScript lint rules (dev) |
| eslint-plugin-react-hooks | 7.1.1 | MIT | https://registry.npmjs.org/eslint-plugin-react-hooks/7.1.1 | React hook lint rules (dev) |
| prettier | 3.9.10 | MIT | https://registry.npmjs.org/prettier/3.9.10 | Formatting (dev) |
| vitest | 5.0.5 | MIT | https://registry.npmjs.org/vitest/5.0.5 | Unit tests (dev) |
| jsdom | 30.1.3 | MIT | https://registry.npmjs.org/jsdom/30.1.3 | Unit-test DOM (dev) |
| @testing-library/react | 16.3.3 | MIT | https://registry.npmjs.org/@testing-library/react/16.3.3 | Component tests (dev) |
| @testing-library/user-event | 14.6.8 | MIT | https://registry.npmjs.org/@testing-library/user-event/14.6.8 | Keyboard and pointer tests (dev) |
| axe-core | 4.14.0 | MPL-2.0 | https://registry.npmjs.org/axe-core/4.14.0 | Accessibility checks (dev); reviewed exception below |
| @testing-library/dom | 10.4.2 | MIT | https://registry.npmjs.org/@testing-library/dom/10.4.2 | Required peer of Testing Library React and user-event (dev) |
| @types/react | 19.3.0 | MIT | https://registry.npmjs.org/@types/react/19.3.0 | Required React types for strict TypeScript (dev) |
| @types/react-dom | 19.3.0 | MIT | https://registry.npmjs.org/@types/react-dom/19.3.0 | Required React DOM types (dev) |
| @types/node | 24.19.2 | MIT | https://registry.npmjs.org/@types/node/24.19.2 | Node 24 types for Vite and test configuration (dev) |

## Reviewed license exceptions

The three gates (`scripts/check_licenses.py`, `scripts/check_npm_licenses.py` and
`scripts/check_go_licenses.py`) read one allowlist, `scripts/allowed_licenses.py`: MIT, 0BSD,
BSD-2/3/4-Clause, Apache-2.0, ISC, PSF-2.0, Python-2.0, LGPL-2.1/3.0, MPL-2.0, Unlicense
and BlueOak-1.0.0. All three reuse this package-specific exception table; an unknown licence fails.

| package | license | reviewed on and reason |
|---|---|---|
| cffi | MIT-0 (MIT No Attribution) | 21 October 2026: permissive, no conditions; pulled in by cryptography (P08). Reviewed, accepted. |
| axe-core | MPL-2.0 | 28 October 2026: required by U2 for accessibility tests, dev only; retain upstream file-level licence and notices. Checked as an explicit npm exception, not added to the npm allowlist. |
| text-unidecode | Artistic License | 28 October 2026: inspected the installed 1.3 LICENSE.txt; explicitly choose its Artistic alternative. Dev-only pytest-playwright → python-slugify dependency; keep the standard unmodified source package and upstream notices. |
| @csstools/color-helpers | MIT-0 | 28 October 2026: no-attribution MIT; jsdom CSS colour support, dev only. |
| @csstools/css-syntax-patches-for-csstree | MIT-0 | 28 October 2026: no-attribution MIT; jsdom CSS parsing, dev only. |
| argparse | Python-2.0 | 28 October 2026: Python licence, already allowed for Python; npm CLI parsing via js-yaml, dev only; preserve notices. |
| isbot | Unlicense | 28 October 2026: public-domain dedication with permissive fallback; TanStack Router dependency; preserve upstream licence. |
| lru-cache | BlueOak-1.0.0 | 28 October 2026: permissive copyright/patent grants with notice retention; tooling dependency. |
| minimatch | BlueOak-1.0.0 | 28 October 2026: same permissive terms; ESLint file matching, dev only. |
| mdn-data | CC0-1.0 | 28 October 2026: public-domain CSS metadata, dev only; preserve upstream dedication. |
| caniuse-lite | CC-BY-4.0 | 23 December 2026: browser support data, dev only (eslint-plugin-react-hooks, @babel/core, browserslist); not shipped, attribution kept in the package. |
| lightningcss | MPL-2.0 | 28 October 2026: Vite CSS tooling, dev only; preserve file-level licence and notices, no source modifications. |
| lightningcss-android-arm64 | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-darwin-arm64 | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-darwin-x64 | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-freebsd-x64 | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-linux-arm-gnueabihf | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-linux-arm64-gnu | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-linux-arm64-musl | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-linux-x64-gnu | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-linux-x64-musl | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-win32-arm64-msvc | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
| lightningcss-win32-x64-msvc | MPL-2.0 | 28 October 2026: platform binary of the reviewed lightningcss package, same terms. |
