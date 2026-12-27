#!/bin/bash
# usage: all_groups.sh; everything about pairing and pressing, about an hour and a half
cd "$(dirname "$0")" || exit 1
R=${PB_WORK:-$(cd .. && pwd)/.work}/run
rm -f "$R"/pairing_*.txt "$R"/pairing_*.err "$R"/press_*.txt "$R"/fail_*.log
for g in a b c d e f g h i j k l m n o p q r s; do ./pairing_groups.sh $g; echo "pairing $g done $(date +%H:%M:%S)"; done
for g in 1 2 3 4 5 6; do ./press_groups.sh $g; echo "press $g done $(date +%H:%M:%S)"; done
grep -hv '^exit' "$R"/pairing_*.txt "$R"/press_*.txt | cut -c1-300
echo
failed=$(grep -L '^exit 0$' "$R"/pairing_*.txt "$R"/press_*.txt)
[ -z "$failed" ] || echo "FAILED: $failed"
# a trial in which the emulator stood still is repeated; too many of them would mean that the emulator tests itself
awk '/^[a-z_]+: [0-9]+ of [0-9]+, [0-9]+ excused/ { counted += $4; excused += $5 }
     END { printf "%d trials counted, %d excused\n", counted, excused; exit excused * 9 > counted }' "$R"/pairing_*.txt "$R"/press_*.txt ||
  { echo 'FAILED: more than a tenth of all trials was excused'; exit 1; }
[ -z "$failed" ] && echo 'all passed'
