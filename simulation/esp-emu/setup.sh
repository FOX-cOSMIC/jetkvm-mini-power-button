#!/bin/bash
# usage: setup.sh; called by ../setup.sh esp-emu
# Fetches Espressif's emulator and builds the radio chip program the way JetKVM's README describes it
# (components/jetkvm_c5_wifi/firmware/README.md in github.com/jetkvm/mini): ESP-IDF 5.5.4, their patch, their options.
# The result differs from the image JetKVM ships only in build time and checksums; the emulator needs its symbols.
set -e
here=$(cd "$(dirname "$0")" && pwd); cd "$PB_WORK"
version=1.6.0
case $(uname -s)-$(uname -m) in
  Darwin-arm64)  system=aarch64-apple-darwin;      sum=9d5e3af3ce4b54642f6a4a45957fcae6d0e5628513eaeb01bb72ffd9062169dc ;;
  Linux-aarch64) system=aarch64-unknown-linux-gnu; sum=c13ae18cf8733aa95242a3c232b281b597ab5bc36b80d0fdf0bdf66149217f3f ;;
  Linux-x86_64)  system=x86_64-unknown-linux-gnu;  sum=702c6b3e10eeca2634c4a760cb7f03997a47cbf30c58fc155c95f7b610402dec ;;
  *) echo "Espressif offers no emulator for this system"; exit 1 ;;
esac
if [ ! -e esp-emu ]; then
  rm -rf esp-emu.new; git clone -q --depth 1 -b "v$version" https://github.com/espressif/esp-emulator.git esp-emu.new
  file=esp-emu-$version-$system.tar.gz
  curl -fsSL -o "$file" "https://github.com/espressif/esp-emulator/releases/download/v$version/$file"
  echo "$sum  $file" | shasum -a 256 -c -
  tar -xzf "$file" -C esp-emu.new; rm "$file"
  cp "$(find esp-emu.new -type f -name esp-emu -perm -u+x | head -1)" esp-emu.new/esp-emu
  mv esp-emu.new esp-emu
fi
if [ ! -e c5/src/slave/build/network_adapter.elf ]; then
  mkdir -p c5; hosted=$PB_WORK/mini/managed_components/espressif__esp_hosted
  if [ ! -e c5/idf ]; then
    rm -rf c5/idf.new
    git clone -q --depth 1 -b v5.5.4 https://github.com/espressif/esp-idf.git c5/idf.new
    git -C c5/idf.new submodule update --init --recursive --depth 1
    mv c5/idf.new c5/idf
  fi
  export IDF_TOOLS_PATH=$PB_WORK/c5/tools
  c5/idf/install.sh esp32c5
  rm -rf c5/src; mkdir c5/src; cp -R "$hosted/slave" "$hosted/common" c5/src/
  ( # "set -e" does not count in here
    . c5/idf/export.sh > /dev/null && cd c5/src || exit 1
    patch -p1 < "$PB_WORK/mini/components/jetkvm_c5_wifi/firmware/esp-hosted-mcu-2.12.3-sta-tx-wait.patch" || exit 1
    echo CONFIG_ESP_SDIO_STREAMING_MODE=n > jetkvm.defaults
    cd slave; export SDKCONFIG_DEFAULTS="sdkconfig.defaults;../jetkvm.defaults"
    idf.py set-target esp32c5 && idf.py build
  ) > run/build_c5.log 2>&1 || { tail -30 run/build_c5.log; exit 1; }
fi
for kind in mini c5 board; do venv/bin/python "$here/seed.py" $kind; done
