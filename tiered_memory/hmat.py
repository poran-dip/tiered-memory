"""Simulated pointer-chase latency proxies and theoretical bandwidth limits.

Single runs: chase -s 64 -i 4, bound to each node, HMAT absent, tiering off.
Provenance: docs/calibration/hmat-chase-v1/. End-to-end ns/hop includes the
link and CPU/cache overhead; it is not validation against physical hardware.
"""

from . import pcie

PROFILE = "chase-calibrated-v1"
LATENCIES_NS = {
    ("gen3x4", "pcie"): (103.46, 697.05),
    ("gen3x4", "cxl"): (103.57, 346.89),
    ("gen4x16", "pcie"): (103.57, 670.49),
    ("gen4x16", "cxl"): (103.27, 311.31),
}


def attributes(link, slow_dram):
    key = (link.spec.name, link.latency_name) if link is not None else None
    if slow_dram != "ddr3-1600" or key not in LATENCIES_NS or link != pcie.link_config(*key):
        raise ValueError(
            "No HMAT calibration for this DRAM/link configuration; use DDR3-1600, "
            "gen3x4/gen4x16, pcie/cxl and default link parameters. "
            "Calibrate the new configuration first, or omit --hmat."
        )
    fast_ns, slow_ns = LATENCIES_NS[key]
    slow_mb = min(12800, pcie.max_read_gbs(link) * 1000, pcie.max_write_gbs(link) * 1000)
    return {
        "hmat": True,
        "hmat_fast_ns": round(fast_ns),
        "hmat_slow_ns": round(slow_ns),
        "hmat_fast_mbps": 19200,
        "hmat_slow_mbps": max(1, round(slow_mb)),
        "hmat_profile": PROFILE,
        "hmat_latency_basis": "single-run-pointer-chase-ns-per-hop",
        "hmat_bandwidth_basis": "theoretical-dram-link-payload-limit",
    }
