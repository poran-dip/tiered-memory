# 003 · While the working set fits, the slow tier changes nothing; past fast memory, A fails and B completes

_2026-12-13 · data: [`results/gem5_fs.csv`](../results/gem5_fs.csv), [`results/fs/`](../results/fs/), tables in [`docs/comparison.md`](../docs/comparison.md) · gem5 full-system, X86, Ubuntu 24.04 kernel 6.8.0-52_

## What was run

Nine workloads at a **fits** size (at most 64 MiB) and, except `gemm`, an **over** size (448 MiB; `kvstore` 512 MiB because its table rounds down to a power of two) under configs A, C, D and three B links. Config A has 512 MiB of fast DRAM and no swap. B adds 2 GiB of DDR3-1600 behind a PCIe link on a CPU-less NUMA node. C has 2560 MiB of fast DRAM. D is A plus 2 GiB of swap.

## Findings

**F1 · Established: while the working set fits, the configs agree for seven of nine workloads.** `chase`, `hashjoin`, `graph`, `kvstore`, `sort`, `gemm` and `hotcold` are within 2% of C in ROI time on every config. Adding the slow tier costs nothing while nothing is placed on it.

**F2 · Tentative: `stream` and `kvdecode` differ by up to 13% from C at the fits size, which is not evidence for either side.** Their ROIs are only 9–21 ms and their instruction counts move together with their times (for example `kvdecode` on B: 0.88× time, 0.88× instructions), although B places essentially no traffic on node 1 here. The cause has not been isolated.

**F3 · Established: past fast memory, A cannot run any of the eight workloads.** Seven are killed by the guest's OOM killer (`Out of memory: Killed process` in `board.pc.com_1.device`, about 426 MiB resident). `kvstore` is refused at allocation (`__vm_enough_memory`, then `alloc failed`).

**F4 · Established: B completes all eight on all three links, with the same checksums as the other configs that finished.** This is the capacity result: a machine that could not run the job can run it with the slow tier, without any change to the workload or the kernel.

**F5 · Scope of F4.** A is measured without swap, so A failing shows a capacity limit, not a speed comparison. A real PC with swap is config D, and that comparison is [finding 004](004-b-against-c-and-d.md).

## Gaps in the measurement

- One run per cell, so run-to-run variation is not quantified.
- One over size per workload: nothing shows how the results change further past capacity.

## Future work

- Repeat `stream` and `kvdecode` at the fits size with a longer ROI (more iterations) to settle F2.
- Sweep the working set and the fast-node size.
