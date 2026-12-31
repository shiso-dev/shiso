# The one production image: web, live, the workers, the dispatcher, the Git service and the
# one-shots. Build from the repository root, with the agent's signed files as a named context:
#   docker build -f deploy/prod/Dockerfile --build-context agent-dist=<folder> -t shiso .
# Everything from outside is pinned by digest or checksum.

# Node: the official tarball of the version the dev container has.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS node-amd64
ADD --checksum=sha256:cc2f601cee82d9a5a233302fe307abc600727035fd7d2c3a3571755989e95008 https://nodejs.org/dist/v24.22.0/node-v24.22.0-linux-x64.tar.xz /node.txz

FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS node-arm64
ADD --checksum=sha256:fef00bb4d36e1c50104a9775a10359beee98f162b4104dd12472c75065c6a143 https://nodejs.org/dist/v24.22.0/node-v24.22.0-linux-arm64.tar.xz /node.txz

FROM node-${TARGETARCH} AS node
RUN apt-get update \
 && apt-get install -y --no-install-recommends xz-utils \
 && mkdir /node \
 && tar -C /node --strip-components=1 --no-same-owner -xJf /node.txz \
 && rm -rf /node/include /node/share /node/CHANGELOG.md /node/README.md

FROM ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b AS uv

# The Python packages of uv.lock, without the development group.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS deps
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /opt/shiso
COPY pyproject.toml uv.lock ./
RUN UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON=/usr/local/bin/python3 UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy uv sync --locked --no-dev --no-cache

# The browser bundle. shortcut: its node_modules go into the image whole, development tools
# included, as an add-on's bundle is built there with vite (0168); split them when size matters.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS web
COPY --from=node /node/ /usr/local/
COPY web /opt/shiso/web
WORKDIR /opt/shiso/web
RUN npm ci --no-audit --no-fund && npm run build && rm -rf /root/.npm

# The system programs: Git and ssh for the Git service, pg_dump for backups before a change.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS os
ADD --checksum=sha256:0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76 --chmod=644 https://www.postgresql.org/media/keys/ACCC4CF8.asc /usr/share/keyrings/pgdg.asc
RUN echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git openssh-client postgresql-client-16=16.16-1.pgdg12+1 \
 && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
 && chmod 755 /var/tmp /run/lock \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/* \
 && useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin shiso
# A name for each user id that the Git service gives a repository (platform/source/git_service/rules.py):
# ssh works for no user without one. No password, no home, no shell.
RUN seq 20001 65533 | awk '{ print "git" $1 ":x:" $1 ":" $1 "::/nonexistent:/usr/sbin/nologin" }' >> /etc/passwd

FROM os AS app
COPY --from=node /node/ /usr/local/
COPY --from=deps /opt/venv /opt/venv
COPY platform /opt/shiso/platform
COPY pyproject.toml LICENSE COPYING NOTICE /opt/shiso/
COPY agent/release-key.pub /opt/shiso/agent/
COPY docs/protocol/schemas /opt/shiso/docs/protocol/schemas
COPY --from=web /opt/shiso/web /opt/shiso/web
# The agent's files, each by name, as the folder has no .dockerignore of its own: without one of them
# the build stops. The last is there only in a build with its own key, hence written as a pattern.
COPY --from=agent-dist manifest.json manifest.json.sig \
    shiso-agent-linux-amd64 shiso-agent-helper-linux-amd64 \
    shiso-agent-linux-arm64 shiso-agent-helper-linux-arm64 \
    release-key.pu[b] /opt/shiso/agent-dist/
# A checkout may hand its files over writable for all (a Windows drive in WSL). The root
# filesystem is read-only when it runs, so Python compiles everything now.
RUN find /opt ! -type l -perm /022 -exec chmod go-w {} + \
 && python -m compileall -q /usr/local/lib/python3.12 /opt/shiso/platform
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    SHISO_STATIC_COLLECTED=1 \
    SHISO_STATIC_ROOT=/opt/shiso/static \
    SHISO_AGENT_DIST_DIR=/opt/shiso/agent-dist
WORKDIR /opt/shiso/platform

# Django does not start without keys, so this step makes throwaway ones. A stage of its own:
# nothing of it but the collected folder reaches the image or its history.
FROM app AS static
RUN set -eu; \
    key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }; \
    SHISO_SECRET_KEY="$(key)$(key)" SHISO_MFA_ENCRYPTION_KEY="$(key)" \
    SHISO_VAULT_KEYS="$(key)" SHISO_IDEMPOTENCY_KEYS="$(key)" \
    SHISO_DB_HOST=none SHISO_DB_NAME=none SHISO_DB_USER=none SHISO_DB_PASSWORD=none \
    SHISO_TEMPORAL_ADDRESS=none:7233 \
    python manage.py collectstatic --noinput

FROM app
COPY --from=static /opt/shiso/static /opt/shiso/static
USER 10001:10001
