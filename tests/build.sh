#!/bin/bash
# usage: build.sh <firmware/components> <program>
# Builds the fault search with the firmware's real files.
set -e
here=$(cd "$(dirname "$0")" && pwd); parts=$1; program=$2; tmp=$2.parts
# No FORTIFY: it takes the way sim.c switches tasks for a mistake.
cc="${CC:-cc} -std=gnu11 -g -O2 -U_FORTIFY_SOURCE -fsanitize=undefined -fno-sanitize-recover=all"
cc+=" -Wall -Wextra -Wno-deprecated-declarations"
mkdir -p "$tmp/include"
for part in pb_proto pb_board pb_client jetkvm_power_button; do
  cc+=" -I$parts/$part -I$parts/$part/include"
  # fake.h in place of every header that is not our own
  for header in $(sed -n 's/^#include "\(.*\)"/\1/p' "$parts/$part/$part.c" "$parts/$part/include"/*.h); do
    case $header in pb_*|jetkvm_power_button.h) continue ;; esac
    mkdir -p "$tmp/include/$(dirname "$header")"; echo '#include "fake.h"' > "$tmp/include/$header"
  done
done
cc+=" -I$here -I$tmp/include"
for one in "reset_board pb_board" "reset_client pb_client" "reset_button jetkvm_power_button"; do
  part=${one#* }
  grep -o '\bs_[a-z0-9_]*' "$parts/$part/$part.c" | sort -u | sed 's/.*/{ (void *)\&&, sizeof(&) },/' > "$tmp/$part.list"
  $cc -DRESET="${one% *}" -DFIRMWARE_FILE="\"$part.c\"" -DVARIABLE_LIST="\"$tmp/$part.list\"" -c "$here/device.c" -o "$tmp/$part.o"
done
$cc "$here/search.c" "$here/sim.c" "$parts/pb_proto/pb_proto.c" "$tmp"/*.o -o "$program"
