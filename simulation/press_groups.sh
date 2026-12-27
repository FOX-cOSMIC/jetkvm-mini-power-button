#!/bin/bash
# usage: press_groups.sh <group>; two to four minutes each, about 20 emulated chips at most
# Results: run/press_<scenario>.txt
cd "$(dirname "$0")" || exit 1
export PB_WORK=${PB_WORK:-$(cd .. && pwd)/.work}; R=$PB_WORK/run
# what to run, presses for each pair, pairs
go() { { "$PB_WORK/venv/bin/python" -u press.py "$1" "$2" "$3"; echo "exit $?"; } > "$R/press_$1.txt" 2>&1 & }
case $1 in
  1) go video 12 5; go dropouts 12 5 ;;
  2) go cut 12 5; go poor 10 5 ;;
  3) go cut_long 10 3; go long 10 3; go power_cut 6 4 ;;
  4) go finger 10 6; go finger_long 5 8; go finger_cut 10 5; go board_off 4 1 ;;
  5) go stubborn 10 6; go stubborn_relay 10 4; go finger_quiet 15 5 ;;
  6) go quiet 20 7; { "$PB_WORK/venv/bin/python" -u attack.py; echo "exit $?"; } > "$R/press_attack.txt" 2>&1 & ;;
  *) echo "there is no group $1"; exit 1 ;;
esac
wait
