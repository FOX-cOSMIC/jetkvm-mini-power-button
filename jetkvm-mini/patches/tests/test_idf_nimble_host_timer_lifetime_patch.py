#!/usr/bin/env python3
"""Static contract for the NimBLE fix for the host timer that was freed while in use."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches" / "esp-idf-6.0.2-nimble-host-timer-lifetime.patch"

patch_text = PATCH.read_text(encoding="utf-8")
cmake_text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")

assert "components/bt/host/nimble/nimble/nimble/host/src/ble_hs.c" in patch_text
# The timer is still stopped, and no longer freed, while the host task runs.
assert "         ble_npl_callout_stop(&ble_hs_timer);" in patch_text
assert "-        ble_npl_callout_deinit(&ble_hs_timer);" in patch_text
assert "apply_idf_patch(patches/esp-idf-6.0.2-nimble-host-timer-lifetime.patch)" in cmake_text
