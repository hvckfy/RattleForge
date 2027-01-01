# RattleForge vs Forgejo 17.0.5

These historical numbers apply to the listed alpha builds. For the Fang
0.3.0 development branch, [measure worker contention](../bench/workers/README.md)
separately and repeat the [Forgejo procedure](../bench/forgejo/README.md)
before drawing performance conclusions.

In [alpha.11](https://github.com/hvckfy/RattleForge/actions/runs/52407195635/job/162120817412),
32 clients read a private repository and posted eight comments per 1,024 operations.
RattleForge delivered **442.20 operations/s** and Forgejo **56.18**. The median
paired CPU time per operation was 12.1% of Forgejo’s. The two servers ran on
the same Intel host in four alternating pairs.

| Metric | RattleForge alpha.11 | Forgejo 17.0.5 |
|---|---:|---:|
| p50 (ms) | 70.52 | 554.87 |
| p95 (ms) | 88.44 | 844.91 |
| p99 (ms) | 95.12 | 1,024.40 |
| CPU (µs/op) | 4,161.86 | 34,428.22 |
| Process tree RSS at idle (MiB) | 33.99 | 190.95 |
| Process tree RSS under load (MiB) | 148.63 | 658.33 |
| Linux amd64 executable (MiB) | 15.37 | 117.17 |

The executable sizes are single measurements. Each performance column uses
its own median. The CSV also records the median of the four paired percentages.
The CPU model changed after alpha.10. Both servers ran faster on the new
machine, so the change in absolute throughput cannot be attributed to Fang alone.

[All measured scenarios and metrics (CSV)](forgejo-comparison.csv) · [Benchmark procedure](../bench/forgejo/README.md)

## Run history

Each row compares a release with its own Forgejo control on the same runner. The last three columns use the 32-client mixed workload. Different runner CPUs and release changes make these observations unsuitable for attributing a difference to one patch.

| Release and logs | Commit | Runner CPU | Idle CPU (µs/s) | Ops/s | CPU (µs/op) | p99 (ms) |
|---|---|---|---:|---:|---:|---:|
| [alpha.6](https://github.com/hvckfy/RattleForge/actions/runs/52218354754/attempts/1) | `fae18be094` | AMD EPYC 9V74 | 6,224.27 | 275.66 | 7,066.01 | 144.37 |
| [alpha.7](https://github.com/hvckfy/RattleForge/actions/runs/52251078866/attempts/1) | `2068f841ef` | Intel Xeon 8573C | 0.00 | 294.23 | 6,598.56 | 123.68 |
| [alpha.8](https://github.com/hvckfy/RattleForge/actions/runs/52254634293/attempts/2) | `217e714e19` | AMD EPYC 9V74 | 0.00 | 286.70 | 6,862.74 | 125.55 |
| [alpha.9](https://github.com/hvckfy/RattleForge/actions/runs/52256315555/attempts/3) | `dea2dffc20` | AMD EPYC 7763 | 0.00 | 216.58 | 9,084.75 | 165.44 |
| [alpha.10](https://github.com/hvckfy/RattleForge/actions/runs/52261130725/attempts/1) | `8ebfce8390` | AMD EPYC 7763 | 0.00 | 209.54 | 9,395.98 | 171.76 |
| [alpha.11](https://github.com/hvckfy/RattleForge/actions/runs/52407195635/attempts/1) | `4626d08552` | Intel Xeon 6975P-C | 0.00 | 442.20 | 4,161.86 | 95.12 |

Alpha.6 predates the wakeable Fang listeners. Alpha.7 enables them. In this experiment a zero means that the five-second idle window registered no CPU time at the resolution of the counter.

## What changed between alpha.9 and alpha.10

Alpha.10 sends eligible Smart HTTP reads directly to `git upload-pack`. Discovery and push still use `git http-backend`. Both release jobs reported AMD EPYC 7763 and Git 2.47.3. The jobs ran separately, so the changes below compare absolute medians across runs. They do not isolate the effect of this code change.

| Metric | Alpha.9 | Alpha.10 | Change |
|---|---:|---:|---:|
| Clone CPU, ms/op | 27.23 | 23.32 | −14.4% |
| Fetch CPU, ms/op | 18.19 | 13.78 | −24.2% |
| Clone Git RSS, MiB | 16.11 | 9.39 | −41.7% |
| Clone total RSS, MiB | 54.16 | 47.48 | −12.3% |
| Fetch total RSS, MiB | 50.54 | 42.39 | −16.1% |
| Push CPU, ms/op | 18.03 | 19.26 | +6.9% |
| Push total RSS, MiB | 45.47 | 53.84 | +18.4% |
| Mixed, 32 clients, ops/s | 216.58 | 209.54 | −3.2% |
| Mixed, 32 clients, CPU ms/op | 9.08 | 9.40 | +3.4% |
| Mixed, 32 clients, p99 ms | 165.44 | 171.76 | +3.8% |

During clone, the paired Git RSS ratio narrowed from 177.0% to 101.5% of Forgejo. During fetch, at least one Forgejo window in each run recorded zero Git RSS, so a percentage would be misleading. The unchanged push path also showed large swings in sampled Git RSS. Longer transfer windows are needed to distinguish a sustained memory change from sampling noise.

Both products delivered fewer mixed operations per second in the second job. Forgejo dropped from 28.41 to 25.54 ops/s. That explains why the paired throughput ratio rose from 765.1% to 824.6% even though RattleForge's absolute throughput fell.

## Alpha.10 results

The first two numeric columns show absolute medians. The last column takes the median of four paired ratios, with **Forgejo = 100%**. It can differ from the ratio of the two medians. Higher throughput is better. Lower times and memory are better.

| Workload | Metric | RattleForge | Forgejo | Relative |
|---|---|---:|---:|---:|
| Idle | CPU µs/s | 0.00 | 1,710.27 | 0.0% |
| Idle | App RSS, MiB | 31.84 | 187.30 | 17.1% |
| Idle | Cgroup, MiB | 25.42 | 109.32 | 23.3% |
| Mixed, 32 clients | Ops/s | 209.54 | 25.54 | 824.6% |
| Mixed, 32 clients | CPU µs/op | 9,395.98 | 76,808.58 | 12.2% |
| Mixed, 32 clients | p50, ms | 153.27 | 1,233.49 | 12.4% |
| Mixed, 32 clients | p95, ms | 167.19 | 1,773.27 | 9.4% |
| Mixed, 32 clients | p99, ms | 171.76 | 2,033.09 | 8.4% |
| Mixed, 32 clients | Peak app RSS, MiB | 109.80 | 713.40 | 16.5% |
| Mixed, 32 clients | Peak total RSS, MiB | 116.30 | 930.96 | 13.5% |
| Mixed, 32 clients | Peak cgroup, MiB | 32.16 | 235.55 | 13.6% |
| Tree, 8 clients | Ops/s | 144.72 | 41.56 | 345.8% |
| Tree, 8 clients | CPU µs/op | 13,343.71 | 46,621.93 | 28.9% |
| Tree, 8 clients | p99, ms | 66.47 | 289.68 | 23.2% |
| Blob, 8 clients | Ops/s | 195.27 | 46.91 | 415.8% |
| Blob, 8 clients | CPU µs/op | 9,890.95 | 41,047.16 | 24.1% |
| Blob, 8 clients | p99, ms | 50.32 | 260.74 | 19.1% |
| History, 8 clients | Ops/s | 265.51 | 37.18 | 710.6% |
| History, 8 clients | CPU µs/op | 7,246.17 | 50,654.50 | 14.4% |
| History, 8 clients | p99, ms | 38.03 | 336.01 | 11.3% |
| Issues, 8 clients | Ops/s | 474.69 | 54.55 | 862.9% |
| Issues, 8 clients | CPU µs/op | 3,333.81 | 33,803.73 | 9.9% |
| Issues, 8 clients | p99, ms | 35.66 | 241.62 | 14.8% |
| Clone | Ops/s | 12.73 | 10.76 | 119.2% |
| Clone | CPU µs/op | 23,322.19 | 41,002.19 | 57.1% |
| Clone | Git RSS, MiB | 9.39 | 9.27 | 101.5% |
| Clone | Total RSS, MiB | 47.48 | 294.58 | 16.1% |
| Fetch | Ops/s | 15.65 | 12.70 | 123.3% |
| Fetch | CPU µs/op | 13,781.56 | 30,303.69 | 45.7% |
| Fetch | Git RSS, MiB | 4.42 | 4.04 | — |
| Fetch | Total RSS, MiB | 42.39 | 276.83 | 15.1% |
| Push | Ops/s | 14.12 | 2.36 | 599.0% |
| Push | CPU µs/op | 19,264.88 | 505,807.00 | 3.8% |
| Push | Git RSS, MiB | 15.68 | 19.09 | 83.5% |
| Push | Total RSS, MiB | 53.84 | 406.40 | 13.4% |
| Server executable | MiB | 15.33 | 117.17 | 13.1% |

## How to interpret the results

- The comparison uses the Linux amd64 release binaries, SQLite, two logical CPUs for the server and two others for the generator, a 2 GiB memory ceiling per container and no swap. Both use the same Git version within a run. Each pair starts from a newly seeded installation on loopback. Two pairs run in each order.
- HTML requests use direct HTTPS with a new TLS connection per operation. The benchmark excludes browser rendering, reverse proxies, Actions, SSH and large repositories. Fixed client counts do not measure maximum sustainable throughput.
- Each Git window contains eight operations. That is too few observations for p95 or p99. The 50 ms sampler can miss short-lived Git processes. A dash indicates an unavailable ratio, including any pair with zero Forgejo usage. The CSV keeps the absolute values and the observed range of defined paired ratios.
- Server CPU includes child processes. Total RSS may double-count shared pages. A higher Git-only RSS can coexist with lower total memory use. For example, alpha.8 recorded 16.27 vs 6.40 MiB for Git during clone and 54.48 vs 284.96 MiB overall.
