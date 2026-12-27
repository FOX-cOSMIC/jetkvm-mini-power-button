#!/usr/bin/env python3
"""Static contract for the NimBLE fix for commands that get no answer."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches" / "esp-idf-6.0.2-nimble-hci-timeout.patch"

patch_text = PATCH.read_text(encoding="utf-8")
cmake_text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")

assert "components/bt/host/nimble/nimble/nimble/host/src/ble_hs_hci.c" in patch_text
# The reset is scheduled after the HCI lock is given back, in no other order.
assert patch_text.index("     ble_hs_hci_unlock();") < patch_text.index("+        ble_hs_sched_reset(reset_reason);")
assert patch_text.count("-        ble_hs_sched_reset(rc);") == 3
assert "apply_idf_patch(patches/esp-idf-6.0.2-nimble-hci-timeout.patch)" in cmake_text
