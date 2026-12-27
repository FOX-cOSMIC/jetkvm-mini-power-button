#!/bin/bash
# usage: pairing_groups.sh <group>; one to four minutes each, about 20 emulated chips at most
# Results: run/pairing_<scenario>.txt; the log of a failed trial: run/fail_<scenario>_<number>.log
cd "$(dirname "$0")" || exit 1
export PB_WORK=${PB_WORK:-$(cd .. && pwd)/.work}; R=$PB_WORK/run; files=()
[ -d "$R" ] || { echo "run simulation/setup.sh first"; exit 1; }
go() { files+=("$R/pairing_$1.txt"); { "$PB_WORK/venv/bin/python" pairing.py "$1" "$2" "$3" 2> "$R/pairing_$1.err"; echo "exit $?"; } > "$R/pairing_$1.txt" & }
case $1 in
  a) go relay_quiet 12 4; go relay_busy 12 4; go hold_button 4 2; go relay_long 4 2 ;;
  b) go cut_at_key 9 3; go cut_at_proof 9 3; go power_after 6 3; go many_times 3 3 ;;
  c) go power_during 12 4; go power_exact 12 4 ;;
  d) go window_closed 5 2; go pair_new_fails 5 2; go new_kvm 5 2; go stranger 5 2 ;;
  e) go crowd 8 2; go neighbours 6 2 ;;
  f) go finger_random 10 5; go finger_public 10 5; go finger_old_id 4 2; go finger_states 4 2; go finger_taken 4 2 ;;
  g) go stranger_occupies 6 3; go stranger_returns 5 3; go half_open 9 3 ;;
  h) go relay_poor 10 5; go pair_again 6 3; go slow_introduction 4 2 ;;
  i) go board_radio_hangs 5 2; go board_radio_silent 5 2; go kvm_radio_hangs 4 2; go radio_off 4 2; go nothing_there 3 3; go time_limits 2 2 ;;
  j) go kvm_radio_silent 4 4; go window_end_hangs 6 4; go after_wifi_setup 4 2 ;;
  k) go kvm_power_cut 12 4; go finger_odd 17 5; go take_back 4 2; go double_tap 2 1 ;;
  l) go power_at_storage 7 4; go little_memory 10 4; go ends_not_reported 4 2 ;;
  # every packet between a program and its radio chip in turn; a few more trials than there are packets
  m) go command_lost 42 9 ;;
  n) go event_lost 58 9 ;;
  o) go command_lost_pairing 74 9 ;;
  p) go event_lost_pairing 94 9 ;;
  q) go board_command_lost 24 3; go board_event_lost 40 6 ;;
  r) go board_event_lost_pairing 92 9 ;;
  s) go many_lost 24 9 ;;
  *) echo "there is no group $1"; exit 1 ;;
esac
wait
# the exit code says whether everything passed
failed=
for file in "${files[@]}"; do
  grep -v '^exit' "$file" | cut -c1-300
  grep -q '^exit 0$' "$file" || failed+=" $file"
done
[ -z "$failed" ] || { echo "FAILED:$failed"; exit 1; }
