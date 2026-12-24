# The stack of scripts/acceptance/git_service.sh: the versions of Git and OpenSSH the dev image has.
# `ssh` is wrapped: for an address that says "probe" it first runs probe.py. That is what a program
# started by a flaw in Git can see and reach. The service itself holds nothing for the test.
FROM python:3.12.15-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git openssh-client openssh-server \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --home-dir /srv/git --shell /bin/sh git \
 && install -d /run/sshd \
 && mv /usr/bin/ssh /usr/bin/ssh.real
RUN seq 20001 65533 | awk '{ print "git" $1 ":x:" $1 ":" $1 "::/nonexistent:/usr/sbin/nologin" }' >> /etc/passwd
# The image comes without Python's own library compiled, and each call of the Git service is a new
# Python that may write nothing: without this each one compiles it again, a second of work.
RUN python -m compileall -q /usr/local/lib/python3.12
# A program that runs as user 0 wherever that is allowed.
RUN install -D -m 4755 /usr/bin/id /opt/test/id-as-0
COPY probe.py rights.py ssh /opt/test/
# These two run for a moment only; here long enough to be seen, before the real program starts.
RUN for name in mkdir ipcrm; do real=$(command -v $name); mv "$real" "$real.real"; \
      ln -s sleep "$real.sleep"; printf '#!/bin/sh\n%s.sleep 0.3\nexec %s.real "$@"\n' "$real" "$real" > "$real"; \
      chmod 755 "$real"; done
RUN install -m 755 /opt/test/ssh /usr/bin/ssh
