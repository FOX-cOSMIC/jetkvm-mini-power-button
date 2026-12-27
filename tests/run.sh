#!/bin/bash
# usage: tests/run.sh [deep]
# Runs the firmware's real C files on this computer and lets everything go
# wrong that can. Up to 2 faults in every combination take about a minute and
# a half, "deep" tries up to 3 and takes ten to fifteen.
# Needs cc, c++, patch, Python 3 and ESP-IDF 6.0.2 (IDF_PATH, or .work/idf from simulation/setup.sh).
here=$(cd "$(dirname "$0")" && pwd); repo=$(dirname "$here")
export PB_WORK=${PB_WORK:-$repo/.work}
idf=${IDF_PATH:-$PB_WORK/idf}; tmp=$PB_WORK/tests; faults=2
[ "${1:-}" = deep ] && faults=3
[ -d "$idf/components/nvs_flash" ] || { echo "ESP-IDF is missing: set IDF_PATH or run simulation/setup.sh"; exit 1; }
mkdir -p "$tmp"; failed=0

# ---- KVM, board, finger and radio
"$here/build.sh" "$repo/firmware/components" "$tmp/search" || exit 1
"$tmp/search" list | tr '\n' '\0' | xargs -0 -n 1 -P 5 "$tmp/search" $faults || failed=1

# ---- Deliberate mistakes in the firmware: each one has to be noticed
if [ $failed = 0 ]; then python3 "$here/mistakes.py" || failed=1
else echo "FAILED  mistakes: not tried, because the search finds something without them"; fi

# ---- Power cuts while ESP-IDF writes to the flash, without and with our correction
fix=$(ls "$repo"/jetkvm-mini/patches/esp-idf-*-nvs-*.patch)
nvs_cut() { # name, further options for patch when it has to change something
  local dir=$tmp/nvs_$1 nvs=$tmp/nvs_$1/components/nvs_flash header source sources=()
  mkdir -p "$nvs" "$dir/include/soc"
  cp -R "$idf/components/nvs_flash/"{src,include,private_include} "$nvs"
  # the ESP-IDF at hand may have the correction already
  if patch -d "$dir" -p1 -R -f -s --dry-run < "$fix" > /dev/null; then
    [ "$1" = fixed ] || patch -d "$dir" -p1 -R -s < "$fix"
  else
    [ "$1" = original ] || patch -d "$dir" -p1 -s < "$fix"
  fi || return 2
  for header in esp_attr esp_err esp_heap_caps esp_log esp_partition esp_rom_crc sdkconfig spi_flash_mmap soc/soc_caps; do
    echo '#include "nvs_fake.h"' > "$dir/include/$header.h"
  done
  for source in "$nvs"/src/*.cpp; do case $source in *encrypted*) ;; *) sources+=("$source") ;; esac; done
  ${CXX:-c++} -std=gnu++20 -O2 -w -DLINUX_TARGET -DNO_DEBUG_STORAGE -I"$here" -I"$dir/include" -I"$nvs/src" -I"$nvs/include" \
    -I"$nvs/private_include" "$here/nvs_cut.cpp" "${sources[@]}" -o "$dir/nvs_cut" || return 2
  "$dir/nvs_cut"
}
said=$(nvs_cut original); [ $? = 1 ] && word="ok    " || { word=FAILED; failed=1; }
echo "$word  flash without the correction has to lose something: $said"
said=$(nvs_cut fixed) && word="ok    " || { word=FAILED; failed=1; }
echo "$word  flash with the correction must not: $said"

[ $failed = 0 ] && echo "all tests passed" || echo "SOME TESTS FAILED"
exit $failed
