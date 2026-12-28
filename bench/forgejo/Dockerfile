ARG BASE
FROM ${BASE}
ARG BENCH_UID
ARG BENCH_GID
RUN apt-get update && apt-get install -y --no-install-recommends git python3 openssl ca-certificates passwd && rm -rf /var/lib/apt/lists/* && groupadd -o -g "$BENCH_GID" bench && useradd --no-log-init -o -u "$BENCH_UID" -g bench -d /state -s /bin/sh bench
USER bench
ENV HOME=/state USER=bench
