# 005 · Node 1 is slower as intended, and latency matters more than bandwidth

_2026-12-13 · data: [`results/gem5_fs.csv`](../results/gem5_fs.csv), [`results/fs/`](../results/fs/) · link model: [`docs/pcie-link.md`](../docs/pcie-link.md)_

## Node checks

Workloads bound to one node with `numactl --membind`, fits-in-node sizes.

| Run                        | Node 0 | Node 1, Gen4 x8 `pcie` | Node 1, no link |
| -------------------------- | -----: | ---------------------: | --------------: |
| `chase -s 64` (ns per hop) |  103.2 |                  672.2 |           106.3 |
| `stream -s 320` (GB/s)     |   6.57 |                   1.83 |            6.29 |

**F1 · Established: node 1 is measurably slower, and the link is why.** DDR3-1600 in place of DDR4-2400 costs about 3 ns per hop and 4% of bandwidth. The link takes `chase` to 6.5× node 0 and `stream` to 0.28×.

**F2 · Open: the added latency is larger than the model's idle figure.** The link adds about 566 ns per hop (672.2 − 106.3), against an expected 427 ns for an idle 64 B read. The difference has not been explained.

**F3 · Established: `stream` on node 1 does not saturate the link.** It reaches 1.83 GB/s against a modeled payload limit of 11.04 GB/s, with the upstream direction 16% busy. With one core and limited outstanding misses it is bound by latency.

## Latency and bandwidth separately, over tier

| Change                                            |   `stream` |     `sort` |      `graph` |
| ------------------------------------------------- | ---------: | ---------: | -----------: |
| Gen3 x4 → Gen4 x16, `pcie` latency (8× bandwidth) |  7% faster |  3% faster | not finished |
| `pcie` → `cxl` latency, Gen3 x4 link              | 15% faster | 14% faster |   43% faster |

**F4 · Established: cutting latency helps far more than adding bandwidth.** Eight times the link rate gains 3–7% where it was measured, while lower latency on the narrowest link gains 14–43%. Link utilization in the over-tier runs never exceeds 28% in either direction.

**F5 · Scope.** The default B CXL column changes link width and latency together. F4 rests on the extra variants (`b_gen4x16-*`, `b_gen3x4-cxl-*`), which change one at a time.

## Gaps in the measurement

- Latency presets are anchored to published round trips, not measured on hardware.
- One core, so the results say nothing about bandwidth-bound multi-core use.
- `graph` has no finished over-tier run on Gen4 x16 with `pcie` latency.

## Future work

- Explain F2, for example by counting page walks that reach node 1.
- Repeat with several cores to find where bandwidth starts to matter.
