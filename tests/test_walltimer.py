"""Host-clock D deadline is independent of simulated progress."""

import time

from tiered_memory.walltimer import WALL_LIMIT_HYPERCALL, wall_timer


def test_wall_timer_sends_hypercall_and_cancels_on_early_exit(tmp_path):
    tx = tmp_path / "util/hypercall_external_signal/transmitter.py"
    tx.parent.mkdir(parents=True)
    tx.write_text(
        "from pathlib import Path\n"
        "def send_signal(pid, event, payload):\n"
        '    Path(__file__).with_suffix(".event").write_text(str(event))\n'
    )
    event = tx.with_suffix(".event")
    with wall_timer(time.monotonic() + 15 * 3600, tmp_path):
        pass
    assert not event.exists()
    with wall_timer(time.monotonic(), tmp_path):
        timeout = time.monotonic() + 5
        while not event.exists() and time.monotonic() < timeout:
            time.sleep(0.01)
    assert event.read_text() == str(WALL_LIMIT_HYPERCALL)
