"""Wake gem5 at a host-clock deadline, including while it is executing native code."""

import os
import select
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

D_MAX_WALL_H = 15
WALL_LIMIT_HYPERCALL = 101


@contextmanager
def wall_timer(deadline, gem5_dir):
    transmitter = gem5_dir / "util/hypercall_external_signal/transmitter.py"
    if not transmitter.is_file():
        raise FileNotFoundError(transmitter)
    # gem5 embeds Python and holds the GIL while simulating. Use an independent
    # host process and cancel it by closing its stdin, including on parent exit.
    cmd = ["python3", __file__, str(os.getpid()), str(deadline), str(transmitter.parent)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as timer:
        try:
            yield
        finally:
            timer.stdin.close()


def wait_for_deadline(pid, deadline, sender_dir):
    sys.path.insert(0, str(sender_dir))
    from transmitter import send_signal

    # Retry if the first wakeup arrived before gem5 installed its signal handler.
    delay = max(0, deadline - time.monotonic())
    while not select.select([sys.stdin], [], [], delay)[0]:
        send_signal(pid, WALL_LIMIT_HYPERCALL, "{}")
        delay = 1


if __name__ == "__main__":
    wait_for_deadline(int(sys.argv[1]), float(sys.argv[2]), Path(sys.argv[3]))
