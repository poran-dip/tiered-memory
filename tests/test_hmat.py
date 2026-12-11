"""Calibration selection and theoretical bandwidth constraints."""

import json
from pathlib import Path

import pytest

from tiered_memory import hmat, pcie


def test_unlinked_dram_requires_calibration():
    with pytest.raises(ValueError, match="No HMAT calibration"):
        hmat.attributes(None, "ddr4-2400")


@pytest.mark.parametrize("link", ["gen3x4", "gen4x16"])
@pytest.mark.parametrize("latency", ["pcie", "cxl"])
def test_final_links_have_slower_remote_hints_and_bounded_bandwidth(link, latency):
    cfg = pcie.link_config(link, latency)
    attrs = hmat.attributes(cfg, "ddr3-1600")
    root = Path(__file__).resolve().parents[1] / "docs/calibration/hmat-chase-v1"
    for node, field in ((0, "hmat_fast_ns"), (1, "hmat_slow_ns")):
        row = json.loads(
            (root / f"hmat-calibrate-{link}-{latency}-node{node}" / "fs_result.json").read_text()
        )
        assert row["outcome"] == "completed"
        assert attrs[field] == round(row["ns_per_work"])
    assert attrs["hmat_slow_ns"] > attrs["hmat_fast_ns"]
    assert 0 < attrs["hmat_slow_mbps"] <= 12800
    # Firmware integer rounding can differ by at most half an MB/s.
    limit = min(pcie.max_read_gbs(cfg), pcie.max_write_gbs(cfg)) * 1000
    assert attrs["hmat_slow_mbps"] <= limit + 0.5


@pytest.mark.parametrize("latency", [float("nan"), float("inf"), 40000])
def test_unencodable_latency_is_rejected(latency):
    cfg = pcie.link_config("gen4x16", rc=latency)
    with pytest.raises(ValueError, match="No HMAT calibration"):
        hmat.attributes(cfg, "ddr3-1600")


@pytest.mark.parametrize(
    "cfg,dram",
    [
        (pcie.link_config("gen4x8"), "ddr3-1600"),
        (pcie.link_config("gen4x16"), "ddr3-2133"),
        (pcie.link_config("gen4x16", tags=128), "ddr3-1600"),
        (pcie.link_config("gen4x16", credits=32), "ddr3-1600"),
    ],
)
def test_uncalibrated_configurations_are_rejected(cfg, dram):
    with pytest.raises(ValueError, match="No HMAT calibration"):
        hmat.attributes(cfg, dram)
