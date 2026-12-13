# Software-Managed PCIe DRAM Memory Tier

Can a commodity PC with no CXL support benefit from a large, slow DRAM tier attached over PCIe, managed by **unmodified Linux** memory management? This repo models that system in [gem5](https://www.gem5.org/) and measures whether it ever beats the same machine without the extra memory.

## The question

A typical commodity system has a fixed amount of fast DRAM (DDR4/DDR5). CXL lets servers add more memory on a separate device, but most consumer PCs don't support it. The simpler alternative studied here: put cheap, older DRAM (DDR3/DDR2 class) behind PCIe and let Linux use it as a second NUMA node.

CXL is the inspiration, not the target. There is no custom page-placement algorithm at first; the point is to find out what the existing Linux NUMA and memory-tiering mechanisms do with the extra capacity.

```
                 CPU
                  │
          Linux VM subsystem
                  │
        ┌─────────┴─────────┐
   NUMA node 0          NUMA node 1
   Fast DRAM, 8 GB      Slow DRAM, 32 GB
   DDR4/5               PCIe + DDR3/DDR2
```

| Config             | Memory                           | Role                           |
| ------------------ | -------------------------------- | ------------------------------ |
| **A** Baseline     | 8 GB fast                        | What a commodity PC has        |
| **B** Proposed     | 8 GB fast + 32 GB slow PCIe DRAM | System under test              |
| **C** Upper bound  | 40 GB fast                       | Ceiling for B                  |
| **D** Conventional | 8 GB fast + NVMe/SSD swap        | Is PCIe DRAM better than swap? |

**Hypothesis.** H₀: adding the slow tier gives no measurable application-level benefit. H₁: for some workloads, especially those with working sets larger than 8 GB, B beats A. The first goal is narrow: find whether even one meaningful workload/configuration exists where B beats A. If none does, the investigation stops there.

## Results

Measured in gem5 full-system at 1/16 scale: 512 MiB fast DRAM plus 2 GiB of slow DRAM behind a modeled PCIe link.

- **Capacity:** past fast memory, config A cannot run any of the eight over-capacity workloads; B runs all eight ([003](findings/003-fits-and-capacity.md)).
- **Against all-fast DRAM:** B is 1.3–5.9× slower with a plain PCIe link, 1.1–2.8× with CXL-like latency ([004](findings/004-b-against-c-and-d.md)).
- **Against swap:** B is 38× faster on `stream` and at least 5× on `kvdecode`; `hashjoin` is close to even, and `graph` is 2.7× faster on swap ([004](findings/004-b-against-c-and-d.md)).
- **Link:** latency matters more than bandwidth ([005](findings/005-link-latency-bandwidth.md)).
- **Linux:** the stock kernel uses node 1 as extra capacity and rarely moves hot pages back ([006](findings/006-linux-placement.md)).

So H₀ is rejected in the capacity sense: there are workloads that only the two-tier system can run. No workload that fits in fast memory shows a reliable speedup.

ROI time and instructions: [`docs/comparison.md`](docs/comparison.md). Every other metric: [`docs/metrics.md`](docs/metrics.md). What the results do not cover: [`docs/limitations.md`](docs/limitations.md).

## Repo layout

```
workloads/          C++ benchmarks with gem5 ROI markers (shared harness: common.h)
configs/run.py      gem5 SE config: one workload, configurable DRAM
configs/sweep.py    gem5 SE sweep over DRAM size -> results/gem5_sweep.csv
configs/fsboard.py  shared gem5 full-system setup (X86, Ubuntu 24.04, KVM boot, ROI CPU switch)
configs/a_baseline.py  config A: 512 MiB fast DRAM, full-system
configs/b_proposed.py  config B: config A + 2 GiB slow DRAM behind PCIe on CPU-less NUMA node 1
configs/link_check.py  checks the PCIe link model alone against tiered_memory/pcie.py (no OS)
configs/c_ideal.py  config C: 2.5 GiB fast DRAM (B's total capacity)
configs/d_swap.py   config D: config A + 2 GiB swap on a second simulated disk
scripts/fs_runs.sh  runs the finding 002 set and the node checks into results/fs/ (parallel with -j)
scripts/make_comparison.py  builds docs/comparison.md, docs/metrics.md and the D estimates
native/sweep_ram.py real machine: cgroup memory limit with swap, finds the slowdown knee
native/bench.py     real machine: working-set size sweep
tiered_memory/      measurement code shared by both sweeps
tests/              pytest suite for tiered_memory/ and the sweeps
scripts/setup.sh    fetches gem5 at a pinned commit, builds everything, prepares the FS disk
scripts/make_disk.sh  copies the Ubuntu disk image, adds the workloads and numactl (needs sudo)
docs/               comparison.md, metrics.md, limitations.md, measurements.md, pcie-link.md, literature-review.md
results/            committed results (gem5_fs.csv, fs/, native_sweep.csv, ...)
findings/           what the results show, one numbered file per finding
third_party/gem5    gem5 checkout (not committed, see Setup)
```

## Workloads

Each workload takes `-s <MiB>` (working set), `-i <iters>` and `-r <seed>`, and prints one `RESULT` line ending in a checksum so any two runs can be confirmed to have done identical work.

| Workload   | Brief class      | Access pattern                                                                        | `work` unit |
| ---------- | ---------------- | ------------------------------------------------------------------------------------- | ----------- |
| `stream`   | bandwidth        | Sequential bandwidth (STREAM triad)                                                   | bytes       |
| `sort`     | random/irregular | Sorting 16-byte records, mixed access                                                 | compares    |
| `gemm`     | compute/matrix   | Blocked matrix multiply, cache-resident (compute control)                             | flops       |
| `chase`    | random/irregular | Dependent pointer chase, pure latency                                                 | hops        |
| `kvdecode` | CPU AI/LLM       | LLM decode: per-layer weight streaming plus a growing KV cache with softmax attention | bytes       |
| `graph`    | graph            | R-MAT power-law graph in CSR: BFS, then pull PageRank; hub vertices are hot           | edges       |
| `kvstore`  | database (OLTP)  | YCSB-B-style hash-table point lookups/updates, scrambled Zipfian keys (`-z`)          | ops         |
| `hashjoin` | database (OLAP)  | No-partition hash join: random build, sequential probe stream + random lookups        | tuples      |
| `hotcold`  | hot/cold skew    | Random line reads, mostly in a hot window first touched last (node 1 over cap)        | accesses    |

`kvstore` also takes `-z <theta>` (Zipfian skew, default 0.99; `0` = uniform). `hotcold` takes `-h <MiB>` (hot window, default 1/8 of `-s`), `-c <percent>` (accesses to the cold rest, default 5) and `-p <phases>` (the hot window moves one window lower each phase, onto pages that start cold; default 1). It is not a brief class: it is the case memory tiering is designed for, so it shows whether the kernel's tiering works at all before the other workloads ask whether it helps them. The list of workloads, their units and default sizes lives in [`tiered_memory/workloads.py`](tiered_memory/workloads.py); every script reads it.

Not covered: compilation and a real CPU LLM run (see [`docs/limitations.md`](docs/limitations.md)).

## Measurements

Every measurement in the project brief has a CSV column: execution time, throughput, IPC, memory bandwidth and latency, local vs remote accesses, page migration/promotion/demotion, swap, PCIe traffic and CPU utilization. [`docs/measurements.md`](docs/measurements.md) maps each one to its columns, where the number comes from, and its caveats. A blank cell means the counter is unavailable; `0` means it was measured and nothing happened.

## Setup

gem5 is not committed to this repo. `scripts/setup.sh` clones it into `third_party/gem5` at the commit pinned in the script (`GEM5_REF`), builds `gem5.opt` and the `m5` library, then builds the workloads:

```bash
scripts/setup.sh                # everything (the gem5 build takes a while)
scripts/setup.sh fetch          # only fetch gem5 at the pinned commit
scripts/setup.sh m5 wl          # any subset of: fetch gem5 m5 wl resources disk
```

`GEM5_REF` is the reproducibility pin for every result: change it deliberately, and override it for a one-off with `GEM5_REF=<commit> scripts/setup.sh`. `GEM5_REPO`, `GEM5_DIR` and `JOBS` can be overridden the same way.

The workloads build into `workloads/build/m5/` (static, with ROI markers, for gem5 SE mode), `workloads/build/m5-fs/` (static, ROI markers as address-mode hypercalls, for gem5 full-system) and `workloads/build/native/` (for real-machine runs).

Full-system runs also need the guest kernel and disk. `scripts/setup.sh resources` downloads the pinned gem5-resources Ubuntu 24.04 kernel and disk image (pinned in `configs/fetch_resources.py`) and records their paths in `third_party/resources.json`. `scripts/setup.sh disk` copies the disk to `third_party/disks/x86-ubuntu-24.04-tm.img` and installs the `m5-fs` workloads and `tiered_memory/` under `/opt/tiered-memory`; rerun it after changing either. The stock image is never modified.

KVM makes the boot take seconds instead of hours. Your user needs read/write access to `/dev/kvm` (`sudo usermod -aG kvm $USER`, then log in again; on WSL2 run `wsl --shutdown` from Windows). Without KVM, pass `--boot-cpu atomic`.

Python tooling (tests, sweeps outside gem5):

```bash
pip install pytest
python3 -m pytest
```

## Running

gem5 sweep (from the repo root):

```bash
python3 configs/sweep.py                       # all workloads, default DRAM sizes
python3 configs/sweep.py --workloads chase --mem 16 32
python3 configs/sweep.py --reparse             # rebuild the CSV from existing m5out/ runs
```

A single gem5 run:

```bash
third_party/gem5/build/X86/gem5.opt -d m5out/stream configs/run.py \
    --binary workloads/build/m5/stream --mem-size 64MiB -- -s 8 -i 2
```

A full-system run (config A, 512 MiB fast DRAM):

```bash
third_party/gem5/build/X86/gem5.opt -d results/fs/a-chase-64 configs/a_baseline.py \
    --workload chase --kvm-no-perf -- -s 64 -i 1
```

Runs whose `-d` directory is under `results/fs/` are the ones kept in git: each also adds a row to `results/gem5_fs.csv`, and `results/fs/.gitignore` keeps only the small files (`fs_result.json`, `roi_stats.json`, `guest_output.txt`, `run.json`, plus partial stats and logs for runs that did not finish). Use any other directory (e.g. `m5out/`) for scratch runs. `scripts/fs_runs.sh` runs the set behind finding 002 and the node checks, not the whole results matrix (see below), skipping runs that are already done:

```bash
scripts/fs_runs.sh -n            # list what would run
scripts/fs_runs.sh -j 3          # run, up to 3 gem5 processes at once
scripts/fs_runs.sh 'stream-448'  # only runs whose name matches
python3 scripts/merge_fs_results.py                # add rows for run directories not in the CSV
python3 -m tiered_memory.fsreport --csv results/gem5_fs.csv results/fs/*/   # rebuild the CSV
```

Runs made on several machines are combined by committing only their `results/fs/<run>/` directories, one branch per machine, then merging the branches and running `scripts/merge_fs_results.py`. It adds a row for each run missing from the CSV (or replaces an unfinished row with its finished rerun) and leaves every other row and every run directory as it is. The full rebuild with `fsreport --csv` also rewrites each run's `fs_result.json` from what its directory holds now, which drops the guest details of unfinished runs whose `guest_output.txt` isn't committed.

`configs/run_all_working_sets.py` runs every workload at each of its working-set tiers under configs A, C and D, into `results/fs/<config>-<workload>-<tier>-<MiB>`. The tiers (sizes in `tiered_memory/workloads.py`, `FS_TIERS`) are **fits** (a sanity size, at most 64 MiB), **near** (just fits in config A, 336–384 MiB) and **over** (past config A's capacity, 448 MiB). The fits tier runs first, then everything else longest-first, with a per-run wall-time cap:

```bash
python3 configs/run_all_working_sets.py -n -j 3      # list the runs and the time estimate
python3 configs/run_all_working_sets.py -j 3         # run them (finished runs are skipped)
python3 configs/run_all_working_sets.py --tiers fits # only the sanity sizes
```

The 102-cell matrix in [`docs/comparison.md`](docs/comparison.md) is the fits and over tiers under A, C, D and three B links:

```bash
python3 configs/run_all_working_sets.py --configs a b c d --tiers fits over --b-links gen3x4 gen4x8 -j 3
python3 configs/run_all_working_sets.py --configs b --tiers fits over --b-links gen4x16 --b-latency cxl -j 3
```

Five cells are committed under earlier run names (`a-chase-64`, `c-chase-64`, `d-chase-64`, `d-stream-448`, `b-stream-448`), so these commands run them again under tier names. Add `-n` to list what would run.

The terminal prints the milestones (kernel booted, run script started, ROI begin/end) and a final `FS_RESULT {...}` line. With KVM the boot takes a few seconds of simulated time. Outputs in the `-d` directory:

- `fs_result.json`: the report (gem5 ROI columns, guest Linux columns, `guest` kernel and NUMA nodes). Rebuild it without gem5: `python3 -m tiered_memory.fsreport results/fs/a-chase-64` (works from `roi_stats.json` when `stats.txt` is absent, as in a fresh clone).
- `run.json`: how the run was started: config, workload arguments, config settings, gem5 and repo commits, host CPU/kernel/RAM, start time and wall time.
- `stats.txt`: block 1 is the ROI (all of it is in `roi_stats.json`); `roi_done` marks that the ROI completed.
- `guest_output.txt`: the guest's program output, copied out with gem5's `writefile`.
- `board.pc.com_1.device`: the guest's serial console, i.e. the boot log. Look here first when a run stops early.

Options:

- `--kvm-no-perf` is needed where the host has no hardware perf counters (WSL2, most VMs; check for `cpu` in `/sys/bus/event_source/devices/`).
- `--fast-size` sets the fast DRAM size (A: 512MiB, C: 2560MiB by default).
- `--max-sim-sec` (default 600) ends a run after that much simulated time with no progress. A guest kernel panic cannot stop gem5 while the KVM CPU runs, so this is what ends a failed run.
- `--progress-sec` (default 15): during the ROI, print a progress line about every this many wall-clock seconds: simulated time into the ROI, wall time, instructions so far and the current simulation speed (config D adds how much of the swap file has been written). Once a workload reports it, the line ends with `work N%`: every workload except `sort` issues a hypercall at each percent of its ROI work (`RoiProgress` in `workloads/common.h`), at most 100 per run, and the checks leave every checksum unchanged and move ROI instruction counts by under 0.5% (callgrind). `0` turns it off. Progress lines don't touch the stats.
- `--overwrite` replaces an earlier run's outputs in the `-d` directory. Without it a run refuses to start there, and it always refuses a directory another gem5 process is still writing to.
- `--interactive` boots to a shell instead of running the workload.

Config C (`configs/c_ideal.py`) and D (`configs/d_swap.py`) take the same options and workload arguments. D adds a 2 GiB swap device the guest sees as `/dev/sdb`, set up by the run script before the workload:

```bash
third_party/gem5/build/X86/gem5.opt -d m5out/d-chase-640 configs/d_swap.py \
    --workload chase --kvm-no-perf -- -s 640 -i 1
```

- `--swap-size` (default 2GiB, B's slow-tier size, so B and D add the same capacity).
- `--swap-delay` (default 80us): fixed latency per swap-disk request, standing in for an NVMe SSD's 4 KiB random read. gem5's IDE disk is not an NVMe model, so treat D as context for A vs B rather than a calibrated SSD.
- D needs the disk image rebuilt (`scripts/setup.sh disk`) after this change: it adds a sudoers rule so the guest's unprivileged user can run `mkswap`/`swapon`. If swap setup fails, the run stops before the workload with `SWAP SETUP FAILED` in `guest_output.txt`, rather than silently running as config A. The `guest` entry in `fs_result.json` reports `swap_total_kib`.

Config B (`configs/b_proposed.py`) is config A plus 2 GiB of DDR3-1600 above the fast DRAM, on NUMA node 1 with no CPUs, the way a PCIe or CXL memory expander appears. The DDR3 sits behind a PCIe link (the gem5 fork's `PCIeMemLink`), so every access to node 1 crosses root port, link and device controller both ways ([`docs/pcie-link.md`](docs/pcie-link.md) has the model, its sources and what to expect). Placement is left to the stock kernel: allocations fill node 0 first and fall back to node 1, and NUMA balancing does whatever it does by default.

```bash
third_party/gem5/build/X86/gem5.opt -d m5out/b-chase-64 configs/b_proposed.py \
    --workload chase --kvm-no-perf -- -s 64 -i 1
```

- `--link` (default `gen4x8`): `genNxM`, generation 1-5 and 1-32 lanes, or `none` to put the DDR3 directly on the memory bus (node 1 then differs only in DRAM timing, as before the link existed).
- `--link-latency` (default `pcie`, about 427 ns added to an idle read; `cxl` is about 157 ns), with per-part overrides `--rc-latency`, `--phy-latency` and `--dev-latency` in ns. `--link-tags` (256) and `--link-credits` (64) limit what is in flight.
- `--slow-dram` (default `ddr3-1600`; `ddr3-2133`, or `ddr4-2400` to make the link the only difference).
- Check the link on its own first, in seconds and without an OS: `configs/link_check.py --mode latency`, then `--mode bandwidth --link gen3x4`. See [`docs/pcie-link.md`](docs/pcie-link.md#checking-it).
- `--fast-size` / `--slow-size` (default 512MiB / 2GiB). Both are placed below the X86 I/O hole at 3 GiB.
- The slow controller sits under `board.memory.slow` (`board.memory.slow.mem` behind the link), so its traffic is counted as remote (`slow_*` columns, `remote_access_frac`). The link adds `link_*` columns: wire bytes with protocol overhead, utilization, round-trip latency, credit stalls.
- `scripts/fs_runs.sh '^b-'` runs B's 448 MiB `stream` runs and the node checks. `configs/run_all_working_sets.py --configs b --b-links gen3x4 gen4x8 gen4x16 --b-latency pcie cxl` sweeps the link over every working-set tier.
- `--numactl=OPTS` (any config) runs the workload under `numactl` with those options, e.g. `--numactl=--membind=1` to put all of it on node 1. It is for checking the nodes, not for experiment runs, where placement is Linux's job. The setting is recorded as the `numactl` column. Needs the disk image rebuilt (`scripts/setup.sh disk`), which installs `numactl`.
- `fs_result.json` and the CSV record the kernel's own placement mechanisms for every run: `guest_numa_balancing`, `guest_demotion_enabled` and `guest_memory_tiers` (tier id and its nodes). On the stock 6.8 kernel, expect node 1 in the same tier as node 0, so no demotion.

Native RAM-limit sweep (needs sudo for the cgroup; run on an otherwise idle machine, since the Linux counters are system-wide):

```bash
sudo python3 native/sweep_ram.py --descend
```

## Development

- Python: ruff + black (line length 100). C++: clang-format, clang-tidy. Markdown/JSON: Prettier, Biome (`pnpm format`).
- `pre-commit install` runs the formatters and linters on each commit.

## Known limitations

See [`docs/limitations.md`](docs/limitations.md). In short: simulation only, 1/16 scale, no memory tiering, one core, and results are relative to the modeled system, not predictions for a product.

## License

Released under the [Apache License 2.0](LICENSE).

gem5 is fetched at build time and remains under its own BSD-3-Clause license.
