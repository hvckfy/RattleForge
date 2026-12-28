# RattleForge vs Forgejo 17.0.5

In the alpha.8 run, 32 clients read a private repository and posted eight comments per 1,024 operations.
RattleForge delivered **286.70 operations/s** and Forgejo **34.95**. RattleForge used 12.3% of Forgejo’s CPU time per operation. The p99 latency was 125.55 ms versus 1,486.87 ms.

[All measured scenarios and metrics (CSV)](forgejo-comparison.csv) · [Benchmark procedure](../bench/forgejo/README.md)

## Run history

Each row compares a release with its own Forgejo control on the same runner. The last three columns use the 32-client mixed workload. Different runner CPUs and release changes make these observations unsuitable for attributing a difference to one patch.

| Release and logs | Commit | Runner CPU | Idle CPU (µs/s) | Ops/s | CPU (µs/op) | p99 (ms) |
|---|---|---|---:|---:|---:|---:|
| [alpha.6](https://github.com/hvckfy/RattleForge/actions/runs/52218354754/attempts/1) | `fae18be094` | AMD EPYC 9V74 | 6,224.27 | 275.66 | 7,066.01 | 144.37 |
| [alpha.7](https://github.com/hvckfy/RattleForge/actions/runs/52251078866/attempts/1) | `2068f841ef` | Intel Xeon 8573C | 0.00 | 294.23 | 6,598.56 | 123.68 |
| [alpha.8](https://github.com/hvckfy/RattleForge/actions/runs/52254634293/attempts/2) | `217e714e19` | AMD EPYC 9V74 | 0.00 | 286.70 | 6,862.74 | 125.55 |

Alpha.6 predates the wakeable Fang listeners. Alpha.7 enables them. In this experiment a zero means that the five-second idle window registered no CPU time at the resolution of the counter.

## Alpha.8 results

The first two numeric columns show absolute medians. The last column takes the median of four paired ratios, with **Forgejo = 100%**. It can differ from the ratio of the two medians. Higher throughput is better. Lower times and memory are better.

| Workload | Metric | RattleForge | Forgejo | Relative |
|---|---|---:|---:|---:|
| Idle | CPU µs/s | 0.00 | 1,173.39 | 0.0% |
| Idle | App RSS, MiB | 31.73 | 186.39 | 17.0% |
| Idle | Cgroup, MiB | 25.08 | 108.48 | 22.9% |
| Mixed, 32 clients | Ops/s | 286.70 | 34.95 | 812.3% |
| Mixed, 32 clients | CPU µs/op | 6,862.74 | 55,585.57 | 12.3% |
| Mixed, 32 clients | p50, ms | 112.10 | 896.53 | 12.5% |
| Mixed, 32 clients | p95, ms | 122.33 | 1,317.07 | 9.5% |
| Mixed, 32 clients | p99, ms | 125.55 | 1,486.87 | 8.5% |
| Mixed, 32 clients | Peak app RSS, MiB | 106.64 | 684.95 | 15.5% |
| Mixed, 32 clients | Peak total RSS, MiB | 113.92 | 920.70 | 12.7% |
| Mixed, 32 clients | Peak cgroup, MiB | 31.09 | 238.42 | 13.0% |
| Tree, 8 clients | Ops/s | 191.89 | 58.11 | 329.5% |
| Tree, 8 clients | CPU µs/op | 10,076.57 | 33,569.99 | 29.9% |
| Tree, 8 clients | p99, ms | 51.00 | 219.15 | 23.3% |
| Blob, 8 clients | Ops/s | 263.40 | 63.56 | 415.8% |
| Blob, 8 clients | CPU µs/op | 7,204.34 | 30,498.75 | 23.6% |
| Blob, 8 clients | p99, ms | 37.64 | 197.79 | 19.1% |
| History, 8 clients | Ops/s | 373.74 | 49.73 | 752.3% |
| History, 8 clients | CPU µs/op | 5,175.95 | 37,515.74 | 13.9% |
| History, 8 clients | p99, ms | 27.32 | 261.61 | 10.5% |
| Issues, 8 clients | Ops/s | 597.30 | 75.49 | 793.9% |
| Issues, 8 clients | CPU µs/op | 2,021.07 | 24,765.42 | 8.2% |
| Issues, 8 clients | p99, ms | 64.83 | 180.52 | 36.5% |
| Clone | Ops/s | 14.65 | 13.19 | 112.0% |
| Clone | CPU µs/op | 22,511.50 | 31,451.31 | 71.6% |
| Clone | Git RSS, MiB | 16.27 | 6.40 | — |
| Clone | Total RSS, MiB | 54.48 | 284.96 | 19.1% |
| Fetch | Ops/s | 17.73 | 15.89 | 111.4% |
| Fetch | CPU µs/op | 15,332.56 | 23,714.56 | 64.9% |
| Fetch | Git RSS, MiB | 7.17 | 0.20 | — |
| Fetch | Total RSS, MiB | 45.46 | 268.88 | 16.8% |
| Push | Ops/s | 17.62 | 2.91 | 610.9% |
| Push | CPU µs/op | 14,823.62 | 402,151.69 | 3.7% |
| Push | Git RSS, MiB | 13.78 | 20.79 | 69.8% |
| Push | Total RSS, MiB | 52.03 | 408.21 | 12.7% |
| Server executable | MiB | 15.30 | 117.17 | 13.1% |

## How to interpret the results

- The comparison uses the Linux amd64 release binaries, SQLite, two logical CPUs for the server and two others for the generator, a 2 GiB memory ceiling per container and no swap. Both use the same Git version within a run. Each pair starts from a newly seeded installation on loopback. Two pairs run in each order.
- HTML requests use direct HTTPS with a new TLS connection per operation. The benchmark excludes browser rendering, reverse proxies, Actions, SSH and large repositories. Fixed client counts do not measure maximum sustainable throughput.
- Each Git window contains eight operations. That is too few observations for p95 or p99. The 50 ms sampler can miss short-lived Git processes. A dash indicates an unavailable ratio, including any pair with zero Forgejo usage. The CSV keeps the absolute values and the observed range of defined paired ratios.
- Server CPU includes child processes. Total RSS may double-count shared pages. A higher Git-only RSS can coexist with lower total memory use. For example, alpha.8 recorded 16.27 vs 6.40 MiB for Git during clone and 54.48 vs 284.96 MiB overall.
- Alpha.9 and earlier use the CGI path for all Git transfers. The direct read RPC first ships in alpha.10. Compare runs using the same client count, hardware and workload before drawing conclusions about this change.
