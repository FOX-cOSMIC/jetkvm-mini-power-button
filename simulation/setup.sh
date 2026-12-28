#!/bin/bash
# usage: setup.sh [mini] [esp-emu]
# Fetches what the simulation needs into .work (or $PB_WORK) and builds the simulated programs.
#   mini      also fetches JetKVM's firmware, puts the power button in and builds it, and the real relay board
#   esp-emu   also fetches Espressif's emulator and builds the Mini's radio chip program (needs mini)
# Needs git, curl, cmake, ninja, Python 3.11 or newer and the libraries of QEMU (README); for "mini" Node.js 22.
# Takes 5 to 15 GB. After an interruption, start it again.
set -e
for tool in git curl cmake ninja; do command -v $tool > /dev/null || { echo "$tool is needed"; exit 1; }; done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11 or newer is needed"; exit 1; }
here=$(cd "$(dirname "$0")" && pwd); repo=$(dirname "$here")
export PB_WORK=${PB_WORK:-$repo/.work}
unset IDF_PATH IDF_PYTHON_ENV_PATH # of another ESP-IDF that is active in this terminal
mkdir -p "$PB_WORK/run"; cd "$PB_WORK"
wants() { case " $wanted " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
wanted="$*"
if wants mini && ! command -v npm > /dev/null; then echo "Node.js is needed"; exit 1; fi

fetch_idf() { # version, folder, chips
  if [ ! -e "$2" ]; then
    rm -rf "$2.new"
    git clone --depth 1 -b "$1" https://github.com/espressif/esp-idf.git "$2.new"
    git -C "$2.new" submodule update --init --recursive --depth 1
    mv "$2.new" "$2"
  fi
  IDF_TOOLS_PATH="$4" "$2/install.sh" "$3"
}
# ESP-IDF 6.0.2 would install the version of August 2025, which loses interrupts of the ESP32-C3: about
# every tenth simulated chip stood still sooner or later.
fetch_qemu() {
  local version=9.2.2_20261109 system sum
  case $(uname -s)-$(uname -m) in
    Darwin-arm64)  system=aarch64-apple-darwin; sum=18b6b9dc75463abce3a2f4c41feb93cc3c400938ced7d60e2cd7634622e250d7 ;;
    Darwin-x86_64) system=x86_64-apple-darwin;  sum=9c5b23881f68b74138a40e687e3d1acb31f7907e5ff9b2f2ee28e5e3f963ef9e ;;
    Linux-aarch64) system=aarch64-linux-gnu;    sum=4038e03d6e312b2372106516855a2c72eda02b49f6480917c55e56e04d958781 ;;
    Linux-x86_64)  system=x86_64-linux-gnu;     sum=afa59465495295b8aa4f804768983fa30b0bbf33d0f68a047f9caa436b9164c0 ;;
    *) echo "Espressif offers no QEMU for this system"; exit 1 ;;
  esac
  local folder=idf-tools/tools/qemu-riscv32/esp_develop_$version file=qemu-riscv32-softmmu-esp_develop_$version-$system.tar.xz
  if [ ! -e "$folder" ]; then
    rm -rf "$folder.new"
    curl -fsSL -o "$file" "https://github.com/espressif/qemu/releases/download/esp-develop-${version/_/-}/$file"
    echo "$sum  $file" | shasum -a 256 -c -
    mkdir -p "$folder.new"; tar -xJf "$file" -C "$folder.new"; rm "$file"
    mv "$folder.new" "$folder"
  fi
  # names the library that is missing; the programs for the real devices build without it
  "$folder/qemu/bin/qemu-system-riscv32" --version > /dev/null ||
    echo "QEMU does not start, so the simulation will not work. README lists the libraries it needs." >&2
}
patch_once() { # folder, patch
  if git -C "$1" apply --reverse --check "$2" 2> /dev/null; then return; fi
  git -C "$1" apply "$2"
}

fetch_idf v6.0.2 idf esp32c3,esp32c6,esp32p4 "$PB_WORK/idf-tools"
fetch_qemu
patch_once idf/components/bt/host/nimble/nimble "$here/nimble-uart.patch"
[ -d venv ] || python3 -m venv venv
venv/bin/python -m pip install -q bumble==0.0.236 esp-idf-nvs-partition-gen
"$here/build.sh" sim

if wants mini; then
  changes=$(cat "$repo"/jetkvm-mini/power-button.patch "$repo"/jetkvm-mini/patches/*.patch | shasum -a 256 | cut -c 1-16)
  if [ -e mini ] && [ "$(cat mini.changes 2> /dev/null)" != "$changes" ]; then
    echo "$PB_WORK/mini has older changes to JetKVM's firmware. Delete that folder and start again."; exit 1
  fi
  if [ ! -e mini ]; then
    rm -rf mini.new
    git clone https://github.com/jetkvm/mini.git mini.new
    git -C mini.new checkout -q ccd40e0ede51eab755323f1fa23f27ce763f80f3
    "$repo/jetkvm-mini/apply.sh" mini.new
    echo "$changes" > mini.changes
    mv mini.new mini
  fi
  "$here/build.sh" board mini
fi
if wants esp-emu; then
  "$here/esp-emu/setup.sh"
fi
echo "ready: $PB_WORK"
