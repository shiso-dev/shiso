# Fixture host for the agent: a distribution with systemd as PID 1, sshd and curl, like a small
# server. Dev only (see deploy/dev/README.md for the container settings systemd needs).
#   docker compose -f deploy/dev/compose.yaml --profile hosts up -d host-debian host-ubuntu
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ENV container=docker DEBIAN_FRONTEND=noninteractive

# socat: forwards 127.0.0.1:8000 to the platform in the dev container (fixture-platform-forward.service).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl dbus openssh-server procps socat systemd systemd-sysv util-linux \
 && rm -rf /var/lib/apt/lists/*

# Drop what a container has no use for, and anything that would make hosts of one image alike:
# /etc/machine-id is created by systemd at the first boot, the SSH host keys by fixture-hostkeys.
RUN systemctl mask getty.target console-getty.service systemd-udevd.service systemd-udev-trigger.service \
      systemd-resolved.service systemd-firstboot.service apt-daily.timer apt-daily-upgrade.timer \
 && systemctl enable ssh.service \
 && rm -f /etc/ssh/ssh_host_*_key* /etc/machine-id /var/lib/dbus/machine-id \
 && mkdir -p /root/.ssh && chmod 700 /root/.ssh

# Key login for root only; the test key is added at run time by scripts/acceptance/a4_enrolment.sh.
COPY sshd-fixture.conf /etc/ssh/sshd_config.d/10-fixture.conf
COPY fixture-hostkeys.service fixture-platform-forward.service /etc/systemd/system/
RUN systemctl enable fixture-hostkeys.service fixture-platform-forward.service

# Packet A6 (helper probes): a fake Odoo configuration owned by an odoo user, 0640 in a 0750
# directory, as a deb install leaves it (only root with CAP_DAC_READ_SEARCH reads it), a
# decoy outside the helper's allow-list, a service whose unit holds a fake secret in Environment=, and
# the link from /var/run/docker.sock to the Docker-in-Docker socket (see compose.yaml, dind).
COPY odoo.conf /etc/odoo/odoo.conf
COPY decoy.conf /etc/shiso-fixture-decoy/decoy.conf
COPY odoo-fixture.service /etc/systemd/system/odoo-fixture.service
COPY fixture-docker.conf /etc/tmpfiles.d/fixture-docker.conf
RUN useradd --system --user-group --no-create-home --shell /usr/sbin/nologin odoo \
 && chown odoo:odoo /etc/odoo /etc/odoo/odoo.conf && chmod 0750 /etc/odoo && chmod 0640 /etc/odoo/odoo.conf \
 && chmod 0700 /etc/shiso-fixture-decoy && chmod 0600 /etc/shiso-fixture-decoy/decoy.conf \
 && mkdir /dind && systemctl enable odoo-fixture.service

STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
