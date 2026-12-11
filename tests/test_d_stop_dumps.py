"""Drive the real D handlers and report writer using a small substitute for gem5."""

import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def board_config(monkeypatch):
    # fsboard imports the board model at module load, even for handler-only tests.
    def install(name, **symbols):
        module = ModuleType(name)
        module.__dict__.update(symbols)
        monkeypatch.setitem(sys.modules, name, module)
        return module

    handlers = {}

    class Handler:
        def __init_subclass__(cls, hypercall_num=None):
            handlers[hypercall_num if hypercall_num is not None else cls.__base__] = cls

        def justification(self):
            return self.reason

    base_names = (
        "AfterBootExitHandler",
        "KernelBootedExitHandler",
        "ScheduledExitEventHandler",
        "WorkBeginExitHandler",
        "WorkEndExitHandler",
    )
    bases = {name: type(name, (Handler,), {}) for name in base_names}
    install("gem5.simulate.exit_handler", ExitHandler=Handler, **bases)
    install("gem5.simulate.exit_event", ExitEvent=SimpleNamespace(MAX_INSTS="max insts"))
    install("gem5.utils.override", overrides=lambda base: lambda method: method)
    install("gem5.components.processors.cpu_types", CPUTypes=Mock())
    models = {
        "gem5.components.boards.x86_board": "X86Board",
        "gem5.components.cachehierarchies.classic.private_l1_private_l2_walk_cache_hierarchy": "PrivateL1PrivateL2WalkCacheHierarchy",
        "gem5.components.memory.abstract_memory_system": "AbstractMemorySystem",
        "gem5.components.processors.simple_switchable_processor": "SimpleSwitchableProcessor",
        "gem5.isas": "ISA",
        "gem5.resources.resource": "DiskImageResource KernelResource",
        "gem5.simulate.simulator": "Simulator",
        "gem5.utils.requires": "requires",
        "m5.params": "AddrRange",
        "m5.objects": "IdeDisk NoncoherentXBar RawDiskImage X86ACPISrat X86ACPISratLAPICAffinity X86ACPISratMemAffinity",
    }
    for module, names in models.items():
        install(module, **dict.fromkeys(names.split(), object))
    install("m5", stats=Mock(), scheduleTickExitAbsolute=Mock())
    path = Path(__file__).resolve().parents[1] / "configs/fsboard.py"
    spec = importlib.util.spec_from_file_location("test_fsboard", path)
    config = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec.loader.exec_module(config)
    return config, handlers


@pytest.mark.parametrize(
    ("event", "reason"),
    [
        ("time", "5x slowest B ROI"),
        ("instructions", "ROI exceeded 15B instructions"),
        ("wall", "wall timeout (15 h)"),
        ("wall before ROI", "wall timeout (15 h)"),
    ],
)
def test_stop_dumps_before_exit_and_persists_evidence(
    board_config, monkeypatch, tmp_path, event, reason
):
    fs, handlers = board_config
    active = event != "wall before ROI"
    start_tick, reference_ticks = 700, 200
    ticks = 5 * reference_ticks if event == "time" else 500
    insts = 15_000_000_001 if event == "instructions" else 17
    fs.m5.options = SimpleNamespace(outdir=str(tmp_path))
    fs.m5.curTick = Mock(return_value=start_tick)

    # Only the simulator's dump API can produce stats.txt in this test.
    def dump():
        (tmp_path / "stats.txt").write_text(
            f"---------- Begin Simulation Statistics ----------\nsimTicks {ticks}\n"
            f"simInsts {insts}\nboard.mem.readBursts 41\n---------- End Simulation Statistics ----------\n"
        )

    fs.m5.stats.dump.side_effect = dump
    monkeypatch.setattr(fs, "slowest_b_roi", lambda *args: (reference_ticks, "reference-b"))
    monkeypatch.setattr(fs, "wall_timer", lambda *args: nullcontext())
    sim = Mock()
    factory = Mock(return_value=sim)
    monkeypatch.setattr(fs, "Simulator", factory)

    def run():
        on_instruction = factory.call_args.kwargs["on_exit_event"][fs.ExitEvent.MAX_INSTS]
        assert not on_instruction()
        if active:
            handlers[fs.WorkBeginExitHandler]()._process(sim)
            sim.schedule_max_insts.assert_called_once_with(15_000_000_001)
            fs.m5.scheduleTickExitAbsolute.assert_called_once_with(
                start_tick + 5 * reference_ticks, "5x slowest B ROI"
            )
        fs.m5.stats.dump.assert_not_called()
        fs.m5.curTick.return_value = start_tick + ticks
        if event == "instructions":
            assert on_instruction() is True
        else:
            if event == "time":
                handler = handlers[fs.ScheduledExitEventHandler]()
                handler.reason = fs.m5.scheduleTickExitAbsolute.call_args.args[1]
            else:
                handler = handlers[fs.WALL_LIMIT_HYPERCALL]()
            handler._process(sim)
            assert handler._exit_simulation() is True
        fs.m5.stats.dump.assert_called_once_with()
        assert (tmp_path / "stats.txt").is_file()

    sim.run.side_effect = run
    args = SimpleNamespace(
        workload="chase",
        wl_args=["-s", "64", "-i", "1"],
        roi_cpu="timing",
        clk="3GHz",
        l2="256KiB",
        numactl=None,
        max_wall_h=15,
        max_sim_sec=600,
        progress_sec=0,
    )
    fs.run(object(), args, "D")
    run_info = json.loads((tmp_path / "run.json").read_text())
    report = json.loads((tmp_path / "fs_result.json").read_text())
    assert run_info["exit_cause"] == reason
    assert report["roi_completed"] is False
    assert "sim_sec" not in report and not (tmp_path / "roi_done").exists()
    partial = tmp_path / "partial_roi_stats.json"
    if active:
        assert report["roi_stop_reason"] == reason
        assert (report["partial_roi_ticks"], report["partial_roi_insts"]) == (ticks, insts)
        assert json.loads(partial.read_text())["board.mem.readBursts"] == 41
    else:
        assert not partial.exists() and "roi_stop_reason" not in report
