FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client ca-certificates git passwd python3 python3-yaml tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10002 rattleforge \
    && useradd --uid 10002 --gid 10002 --no-create-home --no-log-init \
        --home-dir /var/lib/rattleforge --shell /usr/sbin/nologin rattleforge \
    && install -d -m 0700 -o 10002 -g 10002 /var/lib/rattleforge /var/lib/rattleforge/repos \
    && install -d -m 0755 /etc/rattleforge /etc/rattleforge/tls /opt/rattleforge-ci

COPY --chmod=0644 ci/planner.py ci/scheduler.py ci/board.py ci/housekeeping.py ci/vm_controller.py /opt/rattleforge-ci/
COPY --chmod=0755 bin/rattleforge /usr/local/bin/rattleforge
COPY --chmod=0755 bin/rattleforge_ssh /usr/local/bin/rattleforge_ssh

COPY docs/licenses/rattle-fang-favicon-Apache-2.0.txt /usr/share/doc/rattleforge/favicon-LICENSE

ENV RF_DATA=/var/lib/rattleforge
WORKDIR /var/lib/rattleforge
USER 10002:10002
EXPOSE 8443
ENTRYPOINT ["/usr/local/bin/rattleforge"]
CMD ["serve-tls"]
