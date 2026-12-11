"""Shared gem5 full-system setup for configs A-D (X86, stock Ubuntu 24.04 kernel and disk).

Imported by configs/<letter>_*.py, which run inside gem5:  gem5.opt configs/a_baseline.py ...

What a run does:
  1. Boot Linux on the KVM CPU (near-native speed, no timing) or, without KVM, the atomic CPU.
  2. The guest runs the script this config hands it through gem5's readfile:
     python3 -m tiered_memory.guest_run <workload> <args>  (from the disk image, see make_disk.sh)
  3. At ROI begin the workload issues hypercall 4: switch to the ROI CPU (timing or O3), reset stats.
  4. At ROI end it issues hypercall 5: dump stats (so block 1 of stats.txt is the ROI, exactly as in
     SE mode), switch back to the boot CPU for the teardown.
  5. The script copies its output to the host (gem5-bridge writefile -> <outdir>/guest_output.txt);
     then the image issues hypercall 3 and the simulation exits.
  6. tiered_memory.fsreport builds the report from the outdir (rerunnable without gem5). If the
     outdir is under results/fs/, the run is also added to results/gem5_fs.csv.

Every run writes run.json (config, arguments, gem5 and repo commits, host) to the outdir, and
refuses an outdir that another gem5 is still using or that holds an earlier run's outputs (pass
--overwrite to replace those).

Kernel and base disk come from gem5-resources (scripts/setup.sh resources writes their local paths to
third_party/resources.json); the disk actually booted is the copy with our binaries added
(scripts/setup.sh disk).
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import m5
from gem5.components.boards.x86_board import X86Board
from gem5.components.cachehierarchies.classic.private_l1_private_l2_walk_cache_hierarchy import (
    PrivateL1PrivateL2WalkCacheHierarchy,
)
from gem5.components.memory.abstract_memory_system import AbstractMemorySystem
from gem5.components.processors.cpu_types import CPUTypes
from gem5.components.processors.simple_switchable_processor import SimpleSwitchableProcessor
from gem5.isas import ISA
from gem5.resources.resource import DiskImageResource, KernelResource
from gem5.simulate.exit_handler import (
    AfterBootExitHandler,
    ExitHandler,
    KernelBootedExitHandler,
    ScheduledExitEventHandler,
    WorkBeginExitHandler,
    WorkEndExitHandler,
)
from gem5.simulate.simulator import Simulator
from gem5.utils.override import overrides
from gem5.utils.requires import requires
from m5.objects import (
    IdeDisk,
    NoncoherentXBar,
    RawDiskImage,
    X86ACPISrat,
    X86ACPISratLAPICAffinity,
    X86ACPISratMemAffinity,
)
from m5.params import AddrRange

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tiered_memory.fsreport import (  # noqa: E402
    CONSOLE_FILE,
    FS_CSV,
    ROI_CAPPED,
    ROI_MARKER,
    ROI_PROGRESS,
    RUN_INFO,
    add_to_csv,
    collect,
    csv_row,
    is_committed_run,
    parse_and_claim,
    release_outdir,
)
from tiered_memory.guest_script import TIERING_MODES, run_script  # noqa: E402
from tiered_memory.hostinfo import GEM5_DIR, file_sha256, git_commit, host_columns  # noqa: E402
from tiered_memory.layout import srat_records  # noqa: E402
from tiered_memory.pcie import (  # noqa: E402
    DLL_OVERHEAD,
    MAX_PAYLOAD,
    MAX_READ_REQ,
    TLP_OVERHEAD,
)
from tiered_memory.progress import WORK_HYPERCALL, Progress  # noqa: E402
from tiered_memory.workloads import NAMES  # noqa: E402

RESOURCES_JSON = REPO / "third_party/resources.json"
DEFAULT_DISK = REPO / "third_party/disks/x86-ubuntu-24.04-tm.img"

CPU = {"kvm": CPUTypes.KVM, "atomic": CPUTypes.ATOMIC, "timing": CPUTypes.TIMING, "o3": CPUTypes.O3}

# This Ubuntu kernel drives gem5's IDE disk through libata, so it is sda, not X86Board's
# default /dev/hda (with hda the guest panics: "Cannot open root device /dev/hda2").
DISK_DEVICE = "/dev/sda"
# A second IDE disk (drive device1, primary slave) is the next libata disk.
SWAP_DEVICE = "/dev/sdb"

TICKS_PER_SEC = 10**12


def add_common_args(p):
    """Arguments every full-system config shares. Workload args go after '--'."""
    p.add_argument("--workload", required=True, choices=NAMES)
    p.add_argument("--kernel", help="explicit guest kernel ELF; overrides resources.json")
    p.add_argument(
        "--hmat",
        action="store_true",
        help="config B: publish HMAT and require distinct guest memory tiers",
    )
    p.add_argument(
        "--expect-oom",
        action="store_true",
        help="accept a workload killed by confirmed guest OOM (A over only)",
    )
    p.add_argument("--cap-references", default="", help=argparse.SUPPRESS)
    p.add_argument(
        "--boot-cpu",
        choices=["kvm", "atomic"],
        default="kvm",
        help="CPU outside the ROI; atomic is the (much slower) fallback without /dev/kvm",
    )
    p.add_argument("--roi-cpu", choices=["timing", "o3"], default="timing")
    p.add_argument(
        "--kvm-no-perf",
        action="store_true",
        help="run KVM without hardware perf counters (needed on WSL2 and most VMs)",
    )
    p.add_argument("--clk", default="3GHz")
    p.add_argument("--l1d", default="32KiB")
    p.add_argument("--l1i", default="32KiB")
    p.add_argument("--l2", default="256KiB", help="kept small, as in configs/run.py")
    p.add_argument("--disk", default=str(DEFAULT_DISK), help="disk image with our binaries")
    p.add_argument(
        "--numactl",
        metavar="OPTS",
        help="run the workload under numactl with these options, e.g. --numactl=--membind=1. "
        "For validating the memory nodes only: experiment runs leave placement to Linux",
    )
    p.add_argument(
        "--overwrite",
        action="store_true",
        help="replace an earlier run's outputs in the -d directory instead of refusing to start",
    )
    p.add_argument(
        "--interactive",
        action="store_true",
        help="boot to a shell instead of running the workload (attach with m5term)",
    )
    p.add_argument(
        "--max-sim-sec",
        type=float,
        default=600,
        help="give up after this much simulated time with no gem5 exit event (boot, ROI begin/end), "
        "or once the ROI itself has run this long. A guest kernel panic under KVM cannot stop gem5 "
        "by itself, so this is what ends a failed run",
    )
    p.add_argument(
        "--progress-sec",
        type=float,
        default=15,
        help="during the ROI, print a progress line about every this many wall-clock seconds "
        "(0 = off). Progress exits do not touch the stats",
    )
    p.add_argument(
        "--tiering",
        choices=TIERING_MODES,
        default="default",
        help="the guest kernel's memory tiering, set before the workload starts: default leaves "
        "Ubuntu's settings alone; on = demotion on and NUMA balancing in memory-tiering mode "
        "(promotion); off = both off. It does nothing without a slow node that the kernel "
        "treats as a lower tier (config B with HMAT)",
    )
    p.add_argument(
        "--roi-cap-sec",
        type=float,
        metavar="SEC",
        help="stop the ROI once it has run this many simulated seconds: the stats so far are kept "
        "(roi_completed=False, censored_* columns, est_roi_sec_linear). Meant for runs that may "
        "take far longer than the configs they are compared with",
    )
    p.add_argument(
        "--roi-cap-insts",
        type=float,
        metavar="N",
        help="the same, once the ROI has committed this many instructions (checked at each "
        "progress sample, so it can overshoot by up to one sample)",
    )
    p.add_argument("wl_args", nargs="*", help="workload arguments, after '--'")


def parse_args(p, validate=None):
    """Validate common and config-specific options before claiming the output directory."""

    def check(args):
        for key in ("max_sim_sec", "roi_cap_sec", "roi_cap_insts"):
            value = getattr(args, key)
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f"--{key.replace('_', '-')} must be finite and positive")
        if not math.isfinite(args.progress_sec) or args.progress_sec < 0:
            raise ValueError("--progress-sec must be finite and nonnegative")
        if validate is not None:
            validate(args)

    return parse_and_claim(p, m5.options.outdir, check)


def _resources():
    if not RESOURCES_JSON.exists():
        _die(f"{RESOURCES_JSON} missing: run scripts/setup.sh resources disk")
    return json.loads(RESOURCES_JSON.read_text())


def build_board(args, memory, swap_device=None, require_tiers=False):
    """X86 board with a boot-CPU/ROI-CPU switchable core and the run script attached.

    swap_device: guest block device the run script turns into swap before the workload (config D).
    """
    kvm = args.boot_cpu == "kvm"
    requires(isa_required=ISA.X86, kvm_required=kvm)

    processor = SimpleSwitchableProcessor(
        starting_core_type=CPU[args.boot_cpu],
        switch_core_type=CPU[args.roi_cpu],
        isa=ISA.X86,
        num_cores=1,
    )
    if kvm and args.kvm_no_perf:
        for core in processor.start:
            core.core.usePerf = False

    board = X86Board(
        clk_freq=args.clk,
        processor=processor,
        memory=memory,
        # The walk-cache variant puts each page-table walker behind an 8 KiB cache. Without it the
        # walker sits directly on the L2 bus as an uncached requestor, and gem5's classic caches
        # panic when its page-table-entry write hits a line the L1D holds Modified (seen as soon as
        # the guest rewrites page tables during the ROI, e.g. while swapping).
        cache_hierarchy=PrivateL1PrivateL2WalkCacheHierarchy(
            l1d_size=args.l1d, l1i_size=args.l1i, l2_size=args.l2
        ),
    )

    res = _resources()
    disk = Path(args.disk)
    if not disk.exists():
        _die(f"{disk} missing: run scripts/setup.sh disk")
    # gem5_init.sh in the image skips systemd with no_systemd: less boot work and fewer
    # background services competing with the workload for the 512 MiB fast tier.
    kernel_args = board.get_default_kernel_args() + ["no_systemd"]
    if args.interactive:
        kernel_args.append("interactive")
    board.set_kernel_disk_workload(
        kernel=KernelResource(local_path=args.kernel or res["kernel"]),
        # make_disk.sh records the partition it actually found the root filesystem on; the
        # gem5-resources metadata value can be wrong (it says 1 for x86-ubuntu-24.04-img 4.0.0).
        disk_image=DiskImageResource(
            local_path=str(disk),
            root_partition=res.get("disk_root_partition", res["root_partition"]),
        ),
        readfile_contents=run_script(
            args.workload,
            args.wl_args,
            swap_device=swap_device,
            numactl=args.numactl,
            tiering=args.tiering,
            require_tiers=require_tiers,
        ),
        kernel_args=kernel_args,
        disk_device=DISK_DEVICE,
    )
    return board


def add_swap_disk(board, image_path, delay):
    """Attach a second IDE disk (the guest sees /dev/sdb) backed by image_path, for swap.

    gem5's IDE disk adds a fixed `delay` per request on top of the modelled DMA transfer; the root
    disk keeps gem5's default (1us) so booting is not slowed. Writes go straight to image_path, a
    sparse file, so swapping does not grow gem5's memory.
    Call after build_board(): X86Board sets up the root disk in set_kernel_disk_workload.
    """
    swap = IdeDisk(driveID="device1", delay=delay)
    swap.image = RawDiskImage(image_file=str(image_path), read_only=False)
    ide = board.pc.south_bridge.ide
    disks = list(ide.disks)
    # X86Board made its [root disk] list a child of the controller. gem5 will not re-parent a list
    # that already has a parent (it only warns, and the new disk would stay orphaned), so detach
    # the old list first and assign the two-disk list fresh.
    ide.clear_child("disks")
    ide.disks = disks + [swap]
    return SWAP_DEVICE


class TwoTierMemory(AbstractMemorySystem):
    """Config B's memory: a fast memory system for node 0 and a slow one right above it for node 1.

    Each tier is an ordinary gem5 memory system (e.g. SingleChannelDDR4_2400), so each keeps its
    own controller and DRAM timing; the slow one may sit behind a PCIe link (LinkedMemory). The
    slow tier is the child named `slow`, which puts "slow" in its controller's stat path; that is
    what gem5stats counts as remote (SLOW_TIER_PATTERN).
    """

    def __init__(self, fast, slow):
        super().__init__()
        self.fast = fast
        self.slow = slow

    def _tiers(self):
        return (self.fast, self.slow)

    @overrides(AbstractMemorySystem)
    def incorporate_memory(self, board):
        for t in self._tiers():
            t.incorporate_memory(board)

    @overrides(AbstractMemorySystem)
    def get_mem_ports(self):
        return [port for t in self._tiers() for port in t.get_mem_ports()]

    @overrides(AbstractMemorySystem)
    def get_memory_controllers(self):
        return [c for t in self._tiers() for c in t.get_memory_controllers()]

    @overrides(AbstractMemorySystem)
    def get_mem_interfaces(self):
        return [m for t in self._tiers() for m in t.get_mem_interfaces()]

    @overrides(AbstractMemorySystem)
    def get_size(self):
        return self.fast.get_size() + self.slow.get_size()

    @overrides(AbstractMemorySystem)
    def set_memory_range(self, ranges):
        # X86Board hands over one range starting at address 0 (see layout.py): fast memory at the
        # bottom of it, slow memory directly above.
        if len(ranges) != 1 or ranges[0].size() != self.get_size():
            raise ValueError(f"TwoTierMemory needs one range of {self.get_size()} bytes")
        self._mem_range = ranges[0]
        fast = self.fast.get_size()
        self.fast.set_memory_range([AddrRange(0, size=fast)])
        self.slow.set_memory_range([AddrRange(fast, size=self.slow.get_size())])

    @overrides(AbstractMemorySystem)
    def get_uninterleaved_range(self):
        return [self._mem_range]


class LinkedMemory(AbstractMemorySystem):
    """A memory system behind a PCIe link (gem5 fork's PCIeMemLink): config B's slow tier.

    The link's host side is the only port the memory bus sees, so every access to this memory
    crosses the link both ways; the memory system itself (e.g. SingleChannelDDR3_1600) is the
    device's DRAM and keeps its own controller and timing. Children: `link`, and `mem` (so the
    controller's stat path is board.memory.slow.mem..., still matched as the slow tier).
    """

    def __init__(self, mem, link):
        super().__init__()
        self.mem = mem
        self.link = link
        self._range = None

    @overrides(AbstractMemorySystem)
    def incorporate_memory(self, board):
        self.mem.incorporate_memory(board)
        ports = [port for _, port in self.mem.get_mem_ports()]
        if len(ports) == 1:
            self.link.mem_side_port = ports[0]
        else:
            # Several channels on the device: an internal bus fans the link out to them.
            self.dev_bus = NoncoherentXBar(
                width=64, frontend_latency=0, forward_latency=0, response_latency=0
            )
            self.link.mem_side_port = self.dev_bus.cpu_side_ports
            for port in ports:
                self.dev_bus.mem_side_ports = port

    @overrides(AbstractMemorySystem)
    def get_mem_ports(self):
        return [(self._range, self.link.cpu_side_port)]

    @overrides(AbstractMemorySystem)
    def get_memory_controllers(self):
        return self.mem.get_memory_controllers()

    @overrides(AbstractMemorySystem)
    def get_mem_interfaces(self):
        return self.mem.get_mem_interfaces()

    @overrides(AbstractMemorySystem)
    def get_size(self):
        return self.mem.get_size()

    @overrides(AbstractMemorySystem)
    def set_memory_range(self, ranges):
        self.mem.set_memory_range(ranges)
        self._range = ranges[0]

    @overrides(AbstractMemorySystem)
    def get_uninterleaved_range(self):
        return self.mem.get_uninterleaved_range()


def make_link(cfg):
    """gem5 PCIeMemLink for a tiered_memory.pcie.LinkConfig. Needs the gem5 fork's link model."""
    try:
        from m5.objects import PCIeMemLink
    except ImportError:
        _die(
            "this gem5 build has no PCIeMemLink: rebuild the gem5 fork at the commit pinned in "
            "scripts/setup.sh (scripts/setup.sh fetch gem5), or run config B with --link none"
        )
    lat = cfg.latency
    return PCIeMemLink(
        gen=cfg.spec.gen,
        lanes=cfg.spec.lanes,
        dll_overhead=DLL_OVERHEAD,
        tlp_overhead=TLP_OVERHEAD,
        max_payload=MAX_PAYLOAD,
        max_read_req=MAX_READ_REQ,
        rc_latency=f"{lat.rc}ns",
        phy_latency=f"{lat.phy}ns",
        dev_latency=f"{lat.dev}ns",
        tags=cfg.tags,
        dev_credits=cfg.credits,
        host_queue=cfg.host_queue,
    )


def add_srat(board, regions):
    """Describe each region to Linux as its own NUMA node with an ACPI SRAT (gem5 fork, 0d92c4d9).

    All CPUs are in node 0; the other nodes have memory only. The table goes in the RSDT and XSDT
    next to X86Board's MADT. Call after the board is built (its workload holds the ACPI tables).
    """
    num_cpus = board.get_processor().get_num_cores()
    cpus, mems = srat_records(regions, num_cpus)
    records = [
        X86ACPISratLAPICAffinity(proximity_domain=c.node, apic_id=c.apic_id) for c in cpus
    ] + [
        X86ACPISratMemAffinity(proximity_domain=m.node, base_address=m.start, length=f"{m.size}B")
        for m in mems
    ]
    srat = X86ACPISrat(records=records, oem_id="gem5")
    ptr = board.workload.acpi_description_table_pointer
    ptr.rsdt.entries.append(srat)
    ptr.xsdt.entries.append(srat)
    return srat


def add_hmat(board, attrs):
    """Publish domain 0 CPU access attributes for both SRAT memory domains."""
    from m5.objects import X86ACPIHmat, X86ACPIHmatLocality, X86ACPIHmatProximityDomain

    records = [X86ACPIHmatProximityDomain(initiator_domain=0, memory_domain=n) for n in (0, 1)]
    # One nanosecond in picoseconds; bandwidth units are MB/s. Both matrices
    # include local DRAM so Linux can compute relative abstract distances.
    records += [
        X86ACPIHmatLocality(
            data_type=0,
            entry_base_unit=1000,
            initiators=[0],
            targets=[0, 1],
            entries=[attrs["hmat_fast_ns"], attrs["hmat_slow_ns"]],
        ),
        X86ACPIHmatLocality(
            data_type=3,
            entry_base_unit=1,
            initiators=[0],
            targets=[0, 1],
            entries=[attrs["hmat_fast_mbps"], attrs["hmat_slow_mbps"]],
        ),
    ]
    table = X86ACPIHmat(records=records, oem_id="gem5")
    ptr = board.workload.acpi_description_table_pointer
    ptr.rsdt.entries.append(table)
    ptr.xsdt.entries.append(table)


PROGRESS_EXIT = "tiered-memory progress"  # exit string of the scheduled progress exits

# Set by run(): the ROI progress tracker, the board (for instruction counts) and an optional
# callable returning extra text for each progress line (e.g. config D's swap usage).
_progress = None
_board = None
_progress_extra = None
_progress_logging = True


def _insts():
    """Instructions committed so far by the cores currently switched in."""
    return sum(core.get_simobject().totalInsts() for core in _board.get_processor().get_cores())


def _schedule_progress():
    interval = _progress.interval
    to_cap = _progress.ticks_to_cap(m5.curTick())
    if to_cap is not None:
        interval = min(interval, to_cap)  # land the next sample on the sim-time cap
    m5.scheduleTickExitAbsolute(m5.curTick() + interval, PROGRESS_EXIT)


def _sim_sec():
    return m5.curTick() / TICKS_PER_SEC


def _install_handlers():
    """Override gem5's hypercall handlers: print boot progress, switch CPUs around the ROI."""

    class Booted(KernelBootedExitHandler):
        @overrides(KernelBootedExitHandler)
        def _process(self, simulator):
            print(f"[{_sim_sec():.2f}s sim] kernel booted")

    class AfterBoot(AfterBootExitHandler):
        @overrides(AfterBootExitHandler)
        def _process(self, simulator):
            print(f"[{_sim_sec():.2f}s sim] guest logged in, starting the run script")

    class RoiBegin(WorkBeginExitHandler):
        @overrides(WorkBeginExitHandler)
        def _process(self, simulator):
            simulator.switch_processor()
            m5.stats.reset()
            print(f"[{_sim_sec():.2f}s sim] ROI begin: switched to the ROI CPU, stats reset")
            if _progress is not None:
                _progress.start(m5.curTick(), _insts(), time.monotonic())
                _schedule_progress()

    class RoiEnd(WorkEndExitHandler):
        @overrides(WorkEndExitHandler)
        def _process(self, simulator):
            if _progress is not None:
                _write_json(ROI_PROGRESS, _progress.snapshot(m5.curTick(), _insts()))
                _progress.stop()
            m5.stats.dump()
            (Path(m5.options.outdir) / ROI_MARKER).touch()
            simulator.switch_processor()
            print(f"[{_sim_sec():.2f}s sim] ROI end: stats dumped, back on the boot CPU")

    class WorkStep(ExitHandler, hypercall_num=WORK_HYPERCALL):
        """The workload finished another percent of its ROI work; shown on the progress lines."""

        @overrides(ExitHandler)
        def _process(self, simulator):
            if _progress is not None:
                _progress.work_step(m5.curTick(), _insts())

        @overrides(ExitHandler)
        def _exit_simulation(self):
            return False

    class ProgressTick(ScheduledExitEventHandler):
        """Prints a progress line and schedules the next one; never touches the stats."""

        _stop = False

        @overrides(ScheduledExitEventHandler)
        def _process(self, simulator):
            if _progress is None or not _progress.active:
                return  # a leftover exit from a finished ROI: ignore it, schedule nothing
            extra = _progress_extra() if _progress_extra else ""
            line = _progress.sample(m5.curTick(), _insts(), time.monotonic(), extra)
            if _progress_logging:
                print(line, flush=True)
            reason = _progress.cap_reason(m5.curTick(), _insts())
            if not reason and _progress.over_budget(m5.curTick()):
                reason = "max-sim-sec"
            if reason:
                # Keep what the ROI measured so far: block 1 of stats.txt is then the partial ROI.
                snap = _progress.snapshot(m5.curTick(), _insts(), reason)
                m5.stats.dump()
                _write_json(ROI_CAPPED, snap)
                _write_json(ROI_PROGRESS, snap)
                print(
                    f"[{_sim_sec():.2f}s sim] ROI cap reached ({reason}) at "
                    f"{snap['sim_sec']:.3f} s into the ROI, work {snap['work_pct']}%; stopping",
                    flush=True,
                )
                _progress.stop()
                self._stop = True
                return
            _schedule_progress()

        @overrides(ScheduledExitEventHandler)
        def _exit_simulation(self):
            return self._stop


def _write_json(name, obj):
    (Path(m5.options.outdir) / name).write_text(json.dumps(obj, sort_keys=True) + "\n")


def _write_run_info(outdir, info):
    (outdir / RUN_INFO).write_text(json.dumps(info, indent=1, sort_keys=True) + "\n")


def _die(msg):
    print(f"error: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run(board, args, config, settings=None, progress_extra=None):
    """Simulate to the end of the guest script, then print a one-line report from the outputs.

    config: the config's letter ("A", "C", "D", ...), recorded in run.json and the results CSV.
    settings: the config's own options worth a CSV column each (e.g. {"fast_size": "512MiB"}).
    progress_extra: optional callable returning extra text for each ROI progress line.
    """
    global _progress, _board, _progress_extra, _progress_logging
    outdir = Path(m5.options.outdir)
    kernel = Path(args.kernel or _resources()["kernel"]).resolve()
    kernel_sha = file_sha256(kernel)
    info = {
        "config": config,
        "workload": args.workload,
        "workload_args": " ".join(args.wl_args),
        "settings": {
            "roi_cpu": args.roi_cpu,
            "clk": args.clk,
            "l2": args.l2,
            "numactl": args.numactl or "none",
            "tiering": args.tiering,
            "kernel_path": str(kernel),
            "kernel_sha256": kernel_sha,
            "expect_oom": args.expect_oom,
            "cap_references": args.cap_references,
            "roi_cap_sec": args.roi_cap_sec if args.roi_cap_sec else "",
            "roi_cap_insts": int(args.roi_cap_insts) if args.roi_cap_insts else "",
            **(settings or {}),
        },
        "argv": sys.argv,
        "gem5_commit": git_commit(GEM5_DIR),
        "repo_commit": git_commit(REPO),
        "host": host_columns(),
        "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _write_run_info(outdir, info)
    wall0 = time.monotonic()
    _board, _progress_extra = board, progress_extra
    _progress_logging = args.progress_sec > 0
    _progress = Progress(
        wall_gap=args.progress_sec or 15,
        # An explicit ROI cap supersedes the legacy ROI time budget. The boot
        # watchdog below remains active between exits.
        max_sim_sec=None if args.roi_cap_sec or args.roi_cap_insts else args.max_sim_sec,
        cap_sec=args.roi_cap_sec,
        cap_insts=args.roi_cap_insts,
    )
    _install_handlers()
    sim = Simulator(board=board)
    # Window per stretch between exit events, not a total budget: gem5 restarts it at each exit.
    sim.set_max_ticks(int(args.max_sim_sec * TICKS_PER_SEC))
    print(f"Booting; guest console: {outdir / CONSOLE_FILE}")
    sim.run()
    cause = sim.get_last_exit_event_cause()
    print(f"EXIT cause={cause} tick={sim.get_current_tick()} ({_sim_sec():.2f}s sim)")
    info.update(wall_sec=round(time.monotonic() - wall0, 1), exit_cause=str(cause))
    _write_run_info(outdir, info)
    if "max tick" in str(cause).lower() or "simulate() limit" in str(cause).lower():
        print(
            f"Gave up after {args.max_sim_sec:g}s of simulated time with no progress. "
            f"The guest probably panicked or hung: tail {outdir / CONSOLE_FILE}"
        )
    row = collect(outdir, args.workload)
    if "checksum" not in row:
        print(f"WARNING: no RESULT line from the guest; check {outdir / CONSOLE_FILE}")
    print("FS_RESULT " + json.dumps(row, sort_keys=True))
    if is_committed_run(outdir):
        add_to_csv(csv_row(outdir, row), FS_CSV)
        print(f"Added to {FS_CSV}")
    release_outdir(outdir)
    if row["outcome"] not in ("completed", "censored", "expected_oom"):
        _die(f"run outcome: {row['outcome']}; inspect guest_output.txt and the console")
