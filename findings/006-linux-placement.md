# 006 · The stock kernel uses node 1 as extra capacity and rarely moves pages back

_2026-12-13 · data: [`results/gem5_fs.csv`](../results/gem5_fs.csv), [`results/fs/`](../results/fs/) · B over tier, default link_

## Kernel settings

Every B run recorded NUMA balancing on, demotion off, and both nodes in the same memory tier. gem5 provides an SRAT but no HMAT, so the kernel is not told that node 1 is slow memory and its tiering path is never exercised.

## Counters

| Workload   | Traffic on node 1 | NUMA hint faults | Pages migrated |
| ---------- | ----------------: | ---------------: | -------------: |
| `hotcold`  |               91% |           51,623 |              0 |
| `hashjoin` |               47% |           52,488 |              0 |
| `graph`    |               44% |            8,008 |              0 |
| `kvstore`  |               26% |           67,605 |              0 |
| `chase`    |               24% |           30,893 |         13,314 |
| `kvdecode` |               15% |           17,111 |              0 |
| `sort`     |               14% |           33,068 |              0 |
| `stream`   |               11% |                0 |              0 |

**F1 · Established: only `chase` had any pages migrated, and nothing was promoted or demoted.** Apart from `stream`, the others take hint faults, which cost time, but move no pages.

**F2 · Established: `hotcold`, the case tiering is built for, stays on the slow node.** Its hot window starts on node 1 and 91% of traffic is still served from there, at 5.9× C.

**F3 · Tentative: migration needs free space in fast DRAM.** With node 0 full and demotion off there is nowhere to promote to. `chase` frees a setup array of one eighth of its working set (56 MiB) before the ROI, and it migrated 52 MiB, which fits this reading.

**F4 · Scope.** These results are about NUMA balancing on a 6.8 kernel with no tiering information. They do not show how Linux memory tiering would behave.

## Gaps in the measurement

- Counters cover the whole process, not only the ROI.
- There is no B run with balancing off, so whether `chase`'s migrations helped is unknown.

## Future work

- Wire the gem5 fork's HMAT classes into config B, use a kernel that places a CPU-less node in a lower tier, enable demotion, and rerun `hotcold`, `graph` and `hashjoin`.
