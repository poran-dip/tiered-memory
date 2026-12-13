# 004 · Past fast memory, B is 1.3–5.9× slower than all-fast DRAM and usually, not always, faster than swap

_2026-12-13 · data: [`results/gem5_fs.csv`](../results/gem5_fs.csv), [`results/fs/`](../results/fs/), [`results/native/`](../results/native/) · over tier, B on the default link (Gen4 x8, `pcie` latency) unless stated_

## B against C

| Workload   |       C |       B | B / C | B CXL / C |
| ---------- | ------: | ------: | ----: | --------: |
| `stream`   | 72.8 ms | 97.1 ms |  1.33 |      1.06 |
| `sort`     |  4.10 s |  5.39 s |  1.32 |      1.12 |
| `kvdecode` |  313 ms |  443 ms |  1.42 |      1.15 |
| `kvstore`  |  2.24 s |  3.23 s |  1.44 |      1.17 |
| `chase`    |  1.04 s |  2.52 s |  2.42 |      1.60 |
| `graph`    |  15.4 s |  53.3 s |  3.46 |      1.89 |
| `hashjoin` |  3.17 s |  11.9 s |  3.76 |      1.94 |
| `hotcold`  |  3.28 s |  19.3 s |  5.89 |      2.80 |

**F1 · Established: B's slowdown against C ranges from 1.3× to 5.9× with a plain PCIe link and 1.1× to 2.8× with CXL-like latency.**

**F2 · Established: B's slowdown is not purely slower memory.** B runs with NUMA balancing on (the kernel's default with two nodes) and C has one node, so B also pays for hint faults and migration. ROI instructions against C are 4.9× for `chase`, 1.36× for `hotcold` and 1.26× for `hashjoin`, and at most 1.15× for the rest. No B run with balancing off exists to separate the two costs.

## B against D

D runs that would have taken too long were stopped by fixed rules (see [`docs/limitations.md`](../docs/limitations.md)). For those, the lower bound is measured, and the estimate assumes the rest of the ROI proceeds like the part that ran.

| Workload   | D ROI reached      | Stopped by       |   B ROI | D / B measured or lower bound | D / B estimated |
| ---------- | ------------------ | ---------------- | ------: | ----------------------------: | --------------: |
| `stream`   | 3.71 s, finished   |                  | 97.1 ms |                           38× |                 |
| `kvdecode` | 2.23 s, 15%        | 5× slowest B     |  443 ms |                        ≥ 5.0× |          33–37× |
| `chase`    | 8.03 s, 5%         | 15B instructions |  2.52 s |                        ≥ 3.2× |          54–59× |
| `sort`     | 10.5 s, no counter | 15B instructions |  5.39 s |                       ≥ 1.95× |            none |
| `hotcold`  | 9.21 s, 24%        | 15B instructions |  19.3 s |                none (≥ 0.48×) |            1.9× |
| `hashjoin` | 12.6 s, 93%        | 15B instructions |  11.9 s |                       ≥ 1.06× |        1.1–1.8× |
| `graph`    | 19.5 s, finished   |                  |  53.3 s |                         0.37× |                 |
| `kvstore`  | never entered ROI  | hung in setup    |  3.23 s |                          none |            none |

The estimates are printed by `python3 scripts/make_comparison.py --extrapolate`. "Average" scales the time to the last reported percent; "trend" extends the slope of the second half of the reported percents. The two agree within 12% for `chase`, `kvdecode`, `hashjoin` and `hotcold`.

**F3 · Established: B beats swap by a wide margin on `stream` (38×) and `kvdecode` (at least 5×).**

**F4 · Tentative: `chase` is probably more than 50× slower on D, and `hotcold` about 1.9×.** `chase` had only done 5% of its work, so its estimate is the weakest.

**F5 · Tentative: `hashjoin` is close to even, and its estimate carries a warning.** It reached 92% at 10.7 s of ROI, then needed 1.35 s and about 2.4 billion instructions for the next percent, against about 0.1 s per percent before. The average and trend figures (13 s) do not include a slowdown like that continuing; at the last step's rate the total would be about 21 s (1.8× B).

**F6 · Established (effect) / hypothesis (cause): `graph` is 2.7× faster on D than on B.** D finished in 19.5 s (1.27× C) while moving 37 MiB in and 59 MiB out of swap. B took 53.3 s with 44% of its memory traffic on node 1 and no pages migrated. A likely explanation is that swapping brings the hot pages into fast DRAM and keeps them there, while B leaves them wherever they were first allocated. Page hotness was not measured.

**F7 · `hotcold` does not test that explanation cleanly.** Its hot window is the last memory touched in setup: on B it therefore starts on node 1, and on D it starts resident. The layout favours D, yet D still comes out behind B (estimated).

**F8 · Supporting, not comparable: natively, the same six D workloads all finish.** Under a 256 MiB cgroup limit on a laptop, ROI times were `hashjoin` 2.1 s, `kvdecode` 4.8 s, `sort` 12.8 s, `hotcold` 99.5 s, `kvstore` 177 s and `chase` 433 s. The machine, the limit and the swap device all differ from gem5, so only the rough ordering is of interest.

## Gaps in the measurement

- One run per cell.
- Five D values are lower bounds or estimates, and `kvstore` has neither.
- D's swap device is gem5's IDE disk with a fixed 80 µs per request, not an NVMe model.

## Future work

- Rerun B with NUMA balancing off to separate memory cost from kernel cost (F2).
- Measure page hotness and placement for `graph` under B and D (F6).
- Diagnose the `kvstore` setup hang under D.
