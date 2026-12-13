#!/usr/bin/env python3
"""Write docs/comparison.md and docs/metrics.md (the v1 matrix) from the committed results.

  python3 scripts/make_comparison.py                 # rewrite both files
  python3 scripts/make_comparison.py --extrapolate   # print the unfinished D runs' estimates

The matrix is every workload's fits and over tier (tiered_memory/workloads.py, FS_TIERS) under
configs A, C, D and three B links. Unfinished runs are read from their fs_result.json and gem5.log.
"""

import argparse
import csv
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tiered_memory.gem5stats import summarize  # noqa: E402
from tiered_memory.workloads import FS_TIERS  # noqa: E402

FS = REPO / "results/fs"
COLUMNS = ("C", "A", "D", "B", "B gen3x4", "B CXL")
B_LINKS = {("gen4x8", "pcie"): "B", ("gen3x4", "pcie"): "B gen3x4", ("gen4x16", "cxl"): "B CXL"}
# (title, CSV column, kind). "count" is an ROI counter, so a stopped run gives a lower bound;
# "rate" is an ROI ratio and "guest" covers the whole guest process, so both need a finished run.
METRICS = (
    ("ROI cycles", "cycles", "count"),
    ("Instructions per cycle", "ipc", "rate"),
    ("Throughput (work units per second)", "throughput", "rate"),
    ("Memory bandwidth, all controllers (GB/s)", "mem_bw_gbs", "rate"),
    ("Memory read latency at the controller (ns)", "avg_mem_lat_ns", "rate"),
    ("L2 misses", "l2_misses", "count"),
    ("DRAM read bursts (64 B)", "dram_rd_bursts", "count"),
    ("DRAM write bursts (64 B)", "dram_wr_bursts", "count"),
    ("Remote share of DRAM bursts", "remote_access_frac", "rate"),
    ("PCIe payload read (bytes)", "pcie_rd_bytes", "count"),
    ("PCIe payload written (bytes)", "pcie_wr_bytes", "count"),
    ("Link wire bandwidth (GB/s)", "link_bw_gbs", "rate"),
    ("Link read round trip (ns)", "link_rd_lat_ns", "rate"),
    ("Link upstream busy share", "link_up_util", "rate"),
    ("Link downstream busy share", "link_down_util", "rate"),
    ("CPU busy share of the ROI", "cpu_busy_frac", "rate"),
    ("CPU utilization of the guest process", "cpu_util", "guest"),
    ("Disk read in the ROI (bytes)", "disk_in_bytes", "count"),
    ("Disk written in the ROI (bytes)", "disk_out_bytes", "count"),
    ("Pages swapped in", "swap_in_pages", "guest"),
    ("Pages swapped out", "swap_out_pages", "guest"),
    ("Major faults", "majflt", "guest"),
    ("NUMA hint faults", "numa_hint_faults", "guest"),
    ("NUMA pages migrated", "numa_pages_migrated", "guest"),
    ("Pages promoted", "promote_pages", "guest"),
    ("Pages demoted", "demote_pages", "guest"),
    ("Page migrations succeeded", "migrate_success", "guest"),
)
PROGRESS = re.compile(r"ROI \+([\d.]+) (ms|s) .*work (\d+)%")


def load():
    with open(REPO / "results/gem5_fs.csv", newline="") as f:
        return {r["run"]: r for r in csv.DictReader(f)}


def column(r):
    if r["config"] != "B":
        return r["config"]
    return B_LINKS.get((r["link"], r["link_latency"]))


def find(rows, wl, tier, col):
    """The run for one cell. Tier-named runs win over the earlier size-named ones."""
    t = FS_TIERS[wl][tier]
    hits = [
        r
        for name, r in rows.items()
        if f"-{wl}-" in name
        and column(r) == col
        and r["numactl"] in ("", "none")
        and r["workload_args"] == f"-s {t.ws} -i {t.iters}"
    ]
    if not hits:
        raise SystemExit(f"no run for {wl} {tier} {col}")
    return sorted(hits, key=lambda r: (r["roi_completed"] != "True", f"-{tier}-" not in r["run"]))[
        0
    ]


def partial(run):
    """(seconds, instructions) a capped run reached, or None if it never entered its ROI."""
    path = FS / run / "fs_result.json"
    d = json.loads(path.read_text()) if path.is_file() else {}
    if "partial_roi_ticks" not in d:
        return None
    return d["partial_roi_ticks"] / 1e12, d["partial_roi_insts"]


def progress(run):
    """[(percent, simulated seconds when first reported)] from a run's gem5.log."""
    out = []
    for m in PROGRESS.finditer((FS / run / "gem5.log").read_text()):
        pct = int(m[3])
        if not out or pct > out[-1][0]:
            out.append((pct, float(m[1]) / (1000 if m[2] == "ms" else 1)))
    return out


def fmt_time(s):
    return f"{s:.3g} s" if s >= 1 else f"{s * 1000:.3g} ms"


def fmt_insts(n):
    return f"{n / 1e9:.3g}G" if n >= 1e9 else f"{n / 1e6:.3g}M"


def fmt_ratio(x):
    return f"{x:.2f}×" if x < 10 else f"{x:.1f}×"


def cell(rows, wl, tier, col, metric):
    r = find(rows, wl, tier, col)
    base = find(rows, wl, tier, "C")
    key, fmt, i = ("sim_sec", fmt_time, 0) if metric == "time" else ("insts", fmt_insts, 1)
    if r["roi_completed"] == "True":
        v = float(r[key])
        return f"{fmt(v)} ({fmt_ratio(v / float(base[key]))})"
    if col == "A":
        return "alloc failed" if r["returncode"] == "1" else "OOM"
    p = partial(r["run"])
    if p is None:
        return "hung"
    return f"> {fmt(p[i])} (> {fmt_ratio(p[i] / float(base[key]))})"


def fmt_value(v):
    """Three significant figures, with k/M/G for large counts."""
    for size, suffix in ((1e9, "G"), (1e6, "M"), (1e4, "k")):
        if abs(v) >= size:
            return f"{v / (1e3 if suffix == 'k' else size):.3g}{suffix}"
    if v == int(v):
        return str(int(v))
    return f"{v:.3g}"


def metric_cell(rows, wl, tier, col, key, kind):
    r = find(rows, wl, tier, col)
    if r["roi_completed"] == "True":
        return fmt_value(float(r[key])) if r.get(key) else "–"
    path = FS / r["run"] / "partial_roi_stats.json"
    if kind != "count" or col == "A" or not path.is_file():
        return "–"
    v = summarize(json.loads(path.read_text())).get(key, "")
    return "–" if v == "" else f"> {fmt_value(float(v))}"


def speedup_cell(rows, wl, tier, col):
    """D time / column time: above 1 means the column is faster than swap."""
    r, d = find(rows, wl, tier, col), find(rows, wl, tier, "D")
    if r["roi_completed"] != "True":
        return "–"
    if d["roi_completed"] == "True":
        return fmt_ratio(float(d["sim_sec"]) / float(r["sim_sec"]))
    p = partial(d["run"])
    return "–" if p is None else f"> {fmt_ratio(p[0] / float(r['sim_sec']))}"


def grid(cell_fn, columns=COLUMNS):
    """One markdown table over the matrix; cell_fn(workload, tier, column) fills it."""
    out = ["| Workload | " + " | ".join(columns) + " |", "| --- |" + " ---: |" * len(columns)]
    for tier in ("fits", "over"):
        for wl, tiers in FS_TIERS.items():
            t = tiers[tier]
            if t is None:
                continue
            cells = [cell_fn(wl, tier, c) for c in columns]
            out.append(f"| `{wl}` {tier} {t.ws} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def table(rows, metric):
    return grid(lambda wl, tier, c: cell(rows, wl, tier, c, metric))


def metrics_page(rows):
    parts = [METRICS_HEADER]
    others = tuple(c for c in COLUMNS if c != "D")
    parts.append("## Speedup over swap (D time / column time)")
    parts.append(grid(lambda wl, tier, c: speedup_cell(rows, wl, tier, c), others))
    for title, key, kind in METRICS:
        cols = tuple(B_LINKS.values()) if key.startswith(("link_", "pcie_")) else COLUMNS
        parts.append(f"## {title}")
        parts.append(
            grid(lambda wl, tier, c, m=(key, kind): metric_cell(rows, wl, tier, c, *m), cols)
        )
    return "\n\n".join(parts) + "\n"


def extrapolate(rows):
    """Print estimated full ROI times for D runs that were stopped."""
    for wl, tiers in FS_TIERS.items():
        if tiers["over"] is None:
            continue
        d, b = find(rows, wl, "over", "D"), find(rows, wl, "over", "B")
        p = None if d["roi_completed"] == "True" else partial(d["run"])
        if p is None:
            continue
        pts = progress(d["run"])
        if not pts:
            print(f"{wl}: no progress counter; D/B > {p[0] / float(b['sim_sec']):.2f}")
            continue
        last, t_last = pts[-1]
        half, t_half = next(x for x in pts if x[0] >= last / 2)
        slope = (t_last - t_half) / (last - half)
        avg, trend = t_last / last * 100, t_last + slope * (100 - last)
        step = t_last - pts[-2][1]
        tail = t_last + step * (100 - last)
        tb = float(b["sim_sec"])
        print(
            f"{wl}: {last}% at {t_last:.2f} s; stopped at {p[0]:.2f} s; average {avg:.1f} s, "
            f"trend {trend:.1f} s, last-step {tail:.1f} s; D/B average {avg / tb:.1f}, "
            f"trend {trend / tb:.1f}, lower bound {p[0] / tb:.2f}"
        )


METRICS_HEADER = """# Metrics for every cell of the v1 matrix

Generated by `python3 scripts/make_comparison.py` from `results/gem5_fs.csv` and `results/fs/`. Do not edit by hand. Columns, rows and runs are those of [`comparison.md`](comparison.md), and [`measurements.md`](measurements.md) says where each number comes from.

`–` means not available: the run did not finish, or the counter does not exist for it. `0` means measured and nothing happened. `>` is a lower bound from a D run stopped part way; rates and whole-process guest counters are not given for stopped runs. The guest counters (CPU utilization, swap, faults, NUMA and migration) cover the whole process, not only the ROI. Throughput units differ by workload, so compare it only along a row. k, M and G are powers of 1000."""


HEADER = """# Comparison: ROI time and instructions across configs

Generated by `python3 scripts/make_comparison.py` from `results/gem5_fs.csv` and `results/fs/`. Do not edit by hand.

Each cell is the value and, in brackets, its ratio to config C for the same workload and size (below 1× means less than C). Each cell is one run.

| Column | Memory |
| --- | --- |
| C | 2560 MiB fast DRAM (reference) |
| A | 512 MiB fast DRAM |
| D | A plus 2 GiB swap on a simulated disk |
| B | A plus 2 GiB DDR3-1600 behind PCIe Gen4 x8, `pcie` latency |
| B gen3x4 | as B, Gen3 x4 link |
| B CXL | as B, Gen4 x16 link, `cxl` latency |

Row labels are workload, tier and working set in MiB. `OOM` and `alloc failed` mean config A could not run it. `>` marks a D run stopped before finishing (a lower bound, see [`limitations.md`](limitations.md)). `hung` means the run never reached its ROI. Instruction counts include guest kernel work (paging, NUMA balancing), not only the workload.
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--extrapolate", action="store_true")
    a = ap.parse_args()
    rows = load()
    if a.extrapolate:
        return extrapolate(rows)
    text = f"{HEADER}\n## ROI time\n\n{table(rows, 'time')}\n\n## ROI instructions\n\n{table(rows, 'insts')}\n"
    (REPO / "docs/comparison.md").write_text(text)
    (REPO / "docs/metrics.md").write_text(metrics_page(rows))
    print("wrote docs/comparison.md and docs/metrics.md")


if __name__ == "__main__":
    main()
