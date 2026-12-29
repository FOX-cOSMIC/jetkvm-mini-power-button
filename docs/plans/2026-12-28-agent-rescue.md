# Plan: an AI agent restarts a crashed computer

Spec: [2026-12-28-agent-rescue.md](../specs/2026-12-28-agent-rescue.md). Failing test first in every step.

## Contract between the steps

`power_status` (View; optional `wait`: integer, 0 to 30 seconds) and `power` (Control; `action`: `wake`, `press`, `force_off`; `presses`: integer) answer with text. Each text starts with one fixed line for programs:

    presses=<n> state=<idle|pressing|searching|pairing|no-button> last=<pressed|not-pressed|unclear|refused|none> picture=<yes|no|unknown> usb=<state> ago=<seconds since the last press ended|none> action=<press|force_off|none>

`power` writes `started` or `nothing-pressed` in front of that line. `action` is the last or the running press. The rest is for the agent.

## Steps

1. **Firmware: tools and roles** (checks 1 to 6). `jetkvm_power_button_press(action, expected)`, `setATXPowerAction` with `presses` (needed over the HTTP API), role lists in `api_core.c`, the two tools in `api_mcp.c`, `docs/api.md`. Host tests next to JetKVM's.
2. **Firmware: Wi-Fi and Bluetooth take turns** (check 10). A lock in `jetkvm_c5_wifi.c` around every search and join on one side and `bt_acquire`/`bt_release` on the other, with an upper limit on both sides. Delete the "pending" record after a refused pairing instead of writing zeros.
3. **Patch and build.** Regenerate `jetkvm-mini/power-button.patch`, build the image, run `tests/run.sh`.
4. **Simulation: MCP client and computer** (checks 1 to 7). An MCP client for `RealMini`, a computer that reacts to the relay (runs, hangs, off, starts; off after 4 seconds of holding, on after a short press), a proxy that loses or doubles HTTP answers.
5. **Simulation: network failures** (checks 9 to 11). Find out how the emulator can take its Wi-Fi away; if it cannot, test the connection logic of `jetkvm_c5_wifi.c` on the computer.
6. **Load, long runs, overflow** (checks 12 to 14).
7. **Real AI agent against the simulation** (check 8).
8. **All old checks again** (check 16), `docs/results.md`, README, review rounds, pull request, merge.

Steps 1 to 3 and steps 4 to 5 run side by side: the first change `jetkvm-mini/`, `firmware/` and `tests/`, the second only `simulation/`.
