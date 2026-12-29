#!/bin/bash
# usage: build.sh sim | board | mini ...
#   sim     both programs for QEMU, as flash images in run/
#   board   the relay board for a real ESP32-C6
#   mini    JetKVM's firmware with the power button for a real Mini W
set -e
here=$(cd "$(dirname "$0")" && pwd); repo=$(dirname "$here")
export PB_WORK=${PB_WORK:-$repo/.work}
. "$here/env.sh"
idf() { # source folder, build folder, log name, further options
  local source=$1 build=$2 log="$PB_WORK/run/build_$3.log"; shift 3
  echo "building $log"
  idf.py -C "$source" -B "$build" -D SDKCONFIG="$build/sdkconfig" "$@" build > "$log" 2>&1 || { tail -30 "$log"; exit 1; }
}
image() { (cd "$1" && esptool --chip esp32c3 merge-bin -o "$2" --pad-to-size 4MB @flash_args > /dev/null); }
for what in "$@"; do
  case $what in
    sim)
      for one in "kvm $here/kvm-sim" "board $repo/firmware/relay-board"; do
        name=${one%% *}; source=${one#* }
        idf "$source" "$PB_WORK/build/$name-sim" "$name" -D SDKCONFIG_DEFAULTS=sdkconfig.sim -D IDF_TARGET=esp32c3
        image "$PB_WORK/build/$name-sim" "$PB_WORK/run/$name.bin"
      done ;;
    board) idf "$repo/firmware/relay-board" "$PB_WORK/build/board-real" board_real -D SDKCONFIG_DEFAULTS=sdkconfig.real -D IDF_TARGET=esp32c6 ;;
    mini)
      # the page, when it is not built yet or was changed since
      (cd "$PB_WORK/mini/frontend/jetkvm-ui"
       if [ ! -e dist-p4 ] || [ -n "$(find src localization/messages -type f -newer dist-p4)" ]; then
         HUSKY=0 npm ci && npm run build:device -- --outDir dist-p4
       fi)
      log=$PB_WORK/run/build_mini.log
      echo "building $log"
      mini() { (cd "$PB_WORK/mini" && idf.py -B build-wifi -DJETKVM_BOARD_VARIANT=wifi build > "$log" 2>&1); }
      # in a new folder, JetKVM's build stops once and asks to be started again
      mini || { grep -q "sdkconfig predates" "$log" && mini; } || { tail -30 "$log"; exit 1; } ;;
    *) echo "unknown: $what"; exit 1 ;;
  esac
done
