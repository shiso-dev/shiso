FROM python:3.12.15-slim-bookworm

ARG TARGETARCH
ARG GO_VERSION=1.27.3
ARG GO_SHA256_amd64=65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40
ARG GO_SHA256_arm64=a06e99309dbcbdca1a8ccd2282c3ee146e55930886e26b4f1193269587165f49
ARG NODE_VERSION=24.22.0
ARG NODE_SHA256_amd64=cc2f601cee82d9a5a233302fe307abc600727035fd7d2c3a3571755989e95008
ARG NODE_SHA256_arm64=fef00bb4d36e1c50104a9775a10359beee98f162b4104dd12472c75065c6a143
ARG UV_VERSION=0.13.4
ARG PLAYWRIGHT_VERSION=1.64.1
ARG USERNAME=dev

# OS packages; psql 16 comes from the PGDG apt repo (bookworm itself ships 15).
# gcc + libc6-dev: cgo for `go test -race` (the agent itself builds with CGO_ENABLED=0).
# openssh-client: the ssh_install management command (A4).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gcc git gnupg libc6-dev openssh-client xz-utils \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
 && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client-16 \
 && rm -rf /var/lib/apt/lists/*

# Go and Node: official tarballs, SHA-256 verified.
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) go_arch=amd64; go_sha="$GO_SHA256_amd64"; node_arch=x64;   node_sha="$NODE_SHA256_amd64" ;; \
      arm64) go_arch=arm64; go_sha="$GO_SHA256_arm64"; node_arch=arm64; node_sha="$NODE_SHA256_arm64" ;; \
      *) echo "unsupported arch ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/go.tgz "https://go.dev/dl/go${GO_VERSION}.linux-${go_arch}.tar.gz"; \
    echo "${go_sha}  /tmp/go.tgz" | sha256sum -c -; \
    tar -C /usr/local -xzf /tmp/go.tgz; \
    curl -fsSL -o /tmp/node.txz "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${node_arch}.tar.xz"; \
    echo "${node_sha}  /tmp/node.txz" | sha256sum -c -; \
    tar -C /usr/local --strip-components=1 --no-same-owner -xJf /tmp/node.txz; \
    rm -f /tmp/go.tgz /tmp/node.txz /usr/local/CHANGELOG.md /usr/local/README.md /usr/local/LICENSE

RUN pip install --no-cache-dir "uv==${UV_VERSION}" \
 && git config --system safe.directory '*'

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
# Match the Python lockfile; browser binaries and OS libraries belong to the image.
RUN npm exec --yes --package="playwright@${PLAYWRIGHT_VERSION}" -- playwright install-deps chromium
RUN PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=120000 \
    npm exec --yes --package="playwright@${PLAYWRIGHT_VERSION}" -- playwright install chromium \
 && chmod -R a+rX /opt/playwright \
 && npm cache clean --force

RUN useradd --create-home --uid 1000 --shell /bin/bash "$USERNAME" \
 && install -d -o "$USERNAME" -g "$USERNAME" /workspaces/shiso/web/node_modules

ENV PATH="/usr/local/go/bin:/home/${USERNAME}/go/bin:${PATH}" \
    GOPATH="/home/${USERNAME}/go" \
    UV_LINK_MODE=copy

USER ${USERNAME}
WORKDIR /workspaces/shiso
