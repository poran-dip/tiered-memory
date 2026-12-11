"""On the prepared simulation machine: RUN_GEM5_FS_TESTS=1 python3 -m pytest -q tests/test_d_stop_gem5.py"""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GEM5 = ROOT / "third_party/gem5/build/X86/gem5.opt"
pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GEM5_FS_TESTS") != "1",
    reason="opt-in full-system smoke tests require the prepared gem5/KVM checkout",
)

# Each case boots the regular D guest. Shrink just the selected threshold so a
# failure can be reproduced without simulating billions of instructions. For the
# wall case, arm the real external timer at ROI begin to reliably exercise a
# mid-ROI dump regardless of how long this machine takes to boot.
DRIVER = """
import runpy
import sys
import time
from contextlib import ExitStack
from pathlib import Path

config = Path.cwd() / "configs"
sys.path.insert(0, str(config))
import fsboard

mode = sys.argv.pop(1)
fsboard.slowest_b_roi = lambda *args: (100_000_000, "test-b") if mode == "time" else None
with ExitStack() as cleanup:
    if mode == "instructions":
        fsboard.D_INST_LIMIT = 100_000
    elif mode == "wall":
        start = fsboard.Progress.start
        timer = fsboard.wall_timer
        def start_and_arm(self, *args):
            start(self, *args)
            cleanup.enter_context(timer(time.monotonic() + 0.05, fsboard.GEM5_DIR))
        fsboard.Progress.start = start_and_arm
    runpy.run_path(str(config / "d_swap.py"), run_name="__main__")
"""


@pytest.mark.parametrize("mode", ["time", "instructions", "wall"])
def test_native_gem5_emits_partial_stats(tmp_path, mode):
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    out = tmp_path / "run"
    command = [
        str(GEM5),
        "-d",
        str(out),
        str(driver),
        mode,
        "--workload",
        "chase",
        "--kvm-no-perf",
        "--",
        "-s",
        "64",
        "-i",
        "1",
    ]
    with (tmp_path / "gem5.log").open("w") as log:
        subprocess.run(
            command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, timeout=600, check=True
        )
    report = json.loads((out / "fs_result.json").read_text())
    raw = json.loads((out / "partial_roi_stats.json").read_text())
    reason = report["roi_stop_reason"]
    assert (
        reason
        == {
            "time": "5x slowest B ROI",
            "instructions": "ROI exceeded 15B instructions",
            "wall": "wall timeout (15 h)",
        }[mode]
    )
    assert report["roi_completed"] is False and not (out / "roi_done").exists()
    assert raw["simTicks"] == report["partial_roi_ticks"] > 0
    assert raw["simInsts"] == report["partial_roi_insts"] > 0
    assert "Begin Simulation Statistics" in (out / "stats.txt").read_text()
