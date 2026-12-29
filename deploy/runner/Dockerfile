FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bubblewrap busybox-static ca-certificates git passwd python3 \
    && rm -rf /var/lib/apt/lists/* \
    && chmod 0755 /usr/bin/bwrap \
    && groupadd --gid 10001 rattleforge-runner \
    && useradd --uid 10001 --gid 10001 --no-create-home --no-log-init \
        --home-dir /var/lib/rattleforge-runner --shell /usr/sbin/nologin rattleforge-runner \
    && install -d -m 0700 -o 10001 -g 10001 /var/lib/rattleforge-runner \
    && install -d -m 0755 /opt/rattleforge-runner /etc/rattleforge-runner

WORKDIR /opt/rattleforge-runner
COPY --chmod=0644 deploy/runner/install-rootfs.sh ./
RUN /bin/sh ./install-rootfs.sh
COPY --chmod=0644 runner/rattleforge_runner.py runner/native_executor.py runner/masking.py runner/transfers.py ./
COPY --chmod=0755 runner/linux_executor.py ./

USER 10001:10001
ENTRYPOINT ["/usr/bin/python3", "-I", "/opt/rattleforge-runner/rattleforge_runner.py"]
CMD ["--help"]
