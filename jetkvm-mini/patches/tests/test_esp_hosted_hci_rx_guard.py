#!/usr/bin/env python3
"""Static contract: Bluetooth packets that arrive while NimBLE is off never reach its freed memory."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches" / "esp_hosted-2.12.3-hci-rx-guard.patch"

patch_text = PATCH.read_text(encoding="utf-8")
cmake_text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")

# "Busy" is set before "up" is read, and switching off does it the other way
# round, so one of the two always sees the other.
handler = patch_text.index("H_WEAK_REF int hci_rx_handler")
assert handler < patch_text.index("atomic_store(&s_rx_busy, true)") < patch_text.index("atomic_load(&s_host_up)")
assert patch_text.index("atomic_store(&s_host_up, false)") < patch_text.index("while (atomic_load(&s_rx_busy))")
assert "atomic_store(&s_host_up, true)" in patch_text
assert "apply_managed_component_patch(patches/esp_hosted-2.12.3-hci-rx-guard.patch)" in cmake_text
