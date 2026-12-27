#!/usr/bin/env python3
"""Static contract for the NVS fix for a power cut while a blob is replaced (ESP-IDF PR 19376)."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches" / "esp-idf-6.0.2-nvs-blob-power-cut.patch"

patch_text = PATCH.read_text(encoding="utf-8")
cmake_text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")

assert "components/nvs_flash/src/nvs_page.cpp" in patch_text
assert "+        if (lastItemIndex != INVALID_ENTRY && item.datatype != ItemType::BLOB_DATA) {" in patch_text
assert "apply_idf_patch(patches/esp-idf-6.0.2-nvs-blob-power-cut.patch)" in cmake_text
