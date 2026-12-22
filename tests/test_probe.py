"""Tests of the mDNS probe tool."""

from __future__ import annotations

import sys

from ._core import ROOT, hap
from .fake_bridge import SETUP_CODE, FakeTadoBridge, Spec, make_controller

sys.path.insert(0, str(ROOT / "tools"))

import tado_probe  # noqa: E402


async def test_probe_reports_the_loss_of_a_pairing(tmp_path, capsys) -> None:
    controller = make_controller()
    bridge = FakeTadoBridge(tmp_path, controller)
    probe = tado_probe.Probe(show_all=False)
    try:
        await bridge.start([Spec("RU1111111111", "Living room", aid=2)])
        unpaired = tado_probe.describe(bridge.driver.mdns_service_info)
        assert tado_probe.is_tado(unpaired)
        assert unpaired["pairing"].startswith("NOT PAIRED")
        assert (unpaired["address"], unpaired["port"]) == ("127.0.0.1", str(bridge.port))
        probe.report("bridge", unpaired)

        await hap.pair_bridge(controller, hap.find_bridges(controller)[0].device_id, SETUP_CODE)
        paired = tado_probe.describe(bridge.driver.mdns_service_info)
        assert paired["pairing"] == "paired"
        probe.report("bridge", paired)
        probe.report("bridge", paired)
        probe.report("bridge", None)
    finally:
        await bridge.stop()

    lines = capsys.readouterr().out.splitlines()
    assert sum("FOUND" in line for line in lines) == 1
    assert sum("CHANGED" in line for line in lines) == 1
    assert any("NOT PAIRED (accepts a new pairing)  ->  paired" in line for line in lines)
    assert "GONE" in lines[-1]
