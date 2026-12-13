# Limitations

## Runs that did not finish

Some D runs would have taken 60–120 host hours or more, so D runs were stopped at whichever of these came first:

1. ROI simulated time reaching 5× that of the slowest finished B run of the same workload.
2. 15 billion ROI instructions.
3. 15 hours of wall clock.

| D run                                  | Stopped by |
| -------------------------------------- | ---------- |
| `kvdecode`                             | rule 1     |
| `chase`, `hashjoin`, `sort`, `hotcold` | rule 2     |
| none                                   | rule 3     |

A stopped run keeps `partial_roi_stats.json` and `gem5.log`. Its values are lower bounds; extrapolations are estimates and are labelled as such.

**`kvstore` on D failed during initialisation.** The guest enabled swap, then logged `ata1: lost interrupt` with a failed `READ DMA`, never reached the ROI, and gem5 gave up after 600 s of simulated time. Both attempts ended the same way. Thrashing during initialisation is the working hypothesis and is not confirmed; a fault in the simulated disk path has not been ruled out.

## Memory placement

- No HMAT, so node 1 is in the same memory tier as node 0 and demotion is off. Linux memory tiering was not tested.
- NUMA balancing is on in B and has nothing to do in the single-node configs. Its cost is part of B's numbers.

## Model

- No physical hardware: every B result comes from simulation.
- The link latency presets come from published measurements. The simulator as a whole is not calibrated against a real machine, so compare configs with each other, not with native times.
- Node 1 is cacheable system RAM with PCIe costs. A real PCIe card without CXL exposes memory through a BAR and would need a driver, so this is a best case for B.
- The slow DRAM is DDR3-1600, since gem5 has no DDR2 model.
- D uses gem5's IDE disk with a fixed 80 µs delay, not an NVMe model.
- One core at 3 GHz with the simple timing CPU, so no out-of-order overlap of misses and no multi-core bandwidth pressure.

## Scale and coverage

- Capacities are 1/16 of the target (512 MiB + 2 GiB for 8 GB + 32 GB). Page size, PCIe latency and the OS footprint do not scale, and caches are kept small.
- One over-capacity size per workload, only just past what fits on A (448 MiB, `kvstore` 512 MiB, against roughly 426 MiB usable). The fast-node size was not varied.
- No compilation workload and no real LLM inference run; `kvdecode` is a decode proxy.
- One run per cell.

## Provenance

- Runs span three gem5 commits (`618cf87`, `68e1dee`, `a64a128`). Matrix cells on `618cf87` include D's `stream` over-tier run and the fits-tier `chase` runs on A, C and D.
- Most `run.json` files record a repo commit marked `-dirty`, so the exact source tree of those runs cannot be recovered from git alone.
