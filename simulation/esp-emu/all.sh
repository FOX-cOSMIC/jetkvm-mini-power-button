#!/bin/bash
# usage: esp-emu/all.sh [1|2|3]; everything with the complete firmware, about two and a half hours (needs setup.sh mini
# esp-emu). With a number only that part; the parts may run at the same time.
# Results: run/real_<scenario>.txt; the log of a failed trial: run/real_fail_<scenario>_<number>.log
cd "$(dirname "$0")/.." || exit 1
export PB_WORK=${PB_WORK:-$(cd .. && pwd)/.work}; R=$PB_WORK/run; files=() only=$1
[ -e "$R/real_mini.bin" ] || { echo "run simulation/setup.sh mini esp-emu first"; exit 1; }
part() { [ -z "$only" ] || [ "$only" = "$1" ]; }
# scenario, trials, trials at the same time; each trial is three emulators or more
go() { files+=("$R/real_$1.txt"); { "$PB_WORK/venv/bin/python" esp-emu/real.py "$1" "$2" "$3"; echo "exit $?"; } > "$R/real_$1.txt" 2>&1 & }
case $only in ''|1|2|3) ;; *) echo "there is no part $only"; exit 1 ;; esac
if part 1; then
go radio_chip_dies 8 2; go radio_chip_late 1 1; go wifi_lost 4 2; go restart_at_press 4 2; go relay_quiet 6 2; wait
go endurance 4 4; go many_times 8 4; wait
go finger_random 6 2; go relay_poor 6 2; go take_back 4 2; go cut_at_key 3 1; go cut_at_proof 3 1; wait
go power_during 4 2; go power_exact 6 2; go kvm_power_cut 6 2; go pair_again 3 1; wait
fi
if part 2; then
# an AI agent restarts a crashed computer
go mcp_roles 1 1; go mcp_press 1 1; go mcp_refused 1 1; go mcp_wait 1 1; wait
go mcp_repeated 3 1; go mcp_results 1 1; go rescue 12 1; wait
# the router fails, and the Mini has to come back
go router_away 3 1; go router_late 2 1; go wifi_and_press 4 1; wait
go router_refuses 2 1; go no_address 2 1; go short_failures 3 1; wait
go radio_chip_restarts 3 3; go driver_spins 1 1; wait
fi
if part 3; then
# what shows only after a long time or with much to do at once
if [ "$(uname)" = Darwin ]; then go dead_link 4 1; else echo 'left out: dead_link (needs macOS)'; fi
go many_rescues 2 2; go fifty_days 8 1; wait
if [ -e "$PB_WORK/node_modules/playwright-core" ]; then go full_house 2 1; wait; else echo 'left out: full_house (see endure.py)'; fi
fi
# the exit code says whether everything passed
failed=
for file in "${files[@]}"; do
  grep '^[a-z_]*: [0-9]* of \|^   ' "$file" | cut -c1-600
  grep -q '^exit 0$' "$file" || failed+=" $file"
done
[ -z "$failed" ] && echo 'all passed' || { echo "FAILED:$failed"; exit 1; }
