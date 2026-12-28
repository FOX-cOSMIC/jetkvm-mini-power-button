# An AI agent restarts a crashed computer

## Goal

The computer has crashed and nobody is near it. An AI agent that talks to the KVM's MCP server (`/api/mcp`) can find out what state the computer is in, force it off, switch it on and see whether that worked. It needs no admin rights, never presses twice by accident, and is never told something that is not true. The KVM comes back by itself after any network failure.

## How it goes

1. The agent calls `power_status`. It reads whether a button is set up, how often it was pressed (`presses`), how the last press ended, whether the computer sends a picture and what its USB connection does.
2. It calls `power` with `press` or `force_off` and the number of presses it has just read. The KVM answers at once that the press has started.
3. It calls `power_status` until the press is over. Every answer says in words what the result means and what to do next.

## Decisions

- Two tools. `power_status` needs the role View, `power` the role Control. JetKVM has one role per tool, and somebody who may only look should see the state too.
- `power` keeps `wake` and gets `press` (short) and `force_off` (11 seconds). It returns when the press has started, not when it is over: the KVM runs one tool call at a time, and a press can take more than a minute.
- `press` and `force_off` need `presses`, the number from `power_status`. If it is not the current one, nothing is pressed, and the answer says so together with the result of the last press. So a call that was sent twice, or repeated after a lost answer, presses once. The comparison and the start happen under one lock.
- If the KVM cannot save the number of a press, it does not press for an agent. After a restart, the same call would press a second time. A person's tap still presses in that case, as the first spec says: it never comes twice. The agent hears that nothing was pressed, and that a person has to use the power panel if that keeps happening.
- Over the HTTP API (`/api/rpc`), `setATXPowerAction` needs the same number, for every role. Without it, nothing is pressed, and the error says to read `presses` with `getPowerButton` and pass it on. The reason: API calls run one after the other, so one can press long after it was sent (in a simulation it switched a starting computer off again), and a call repeated after a lost answer would press twice.
- JetKVM's own page sends no number and works as before. It talks to the KVM over WebRTC, where no call waits behind `power_status`.
- The KVM works on one API call at a time, and up to three more wait. While one agent waits with `wait`, the calls of all others wait too, for up to 30 seconds, and what comes on top of that is told to try again. JetKVM's page is not affected, since it has its own connection. This stays as it is: a KVM usually has one agent, and a press that comes late is still checked against `presses`.
- `power_status` waits up to 10 seconds for a press that is running. An agent has no clock of its own and would otherwise ask again every second.
- With `wait` (0 to 30 seconds), `power_status` also waits for the computer: it answers when a press ends or when the picture or the USB connection changes. The first line has `ago`, the seconds since the last press ended, or `none` when the KVM does not know it, for example after a restart. The reason: in the first trial, one agent looked five times within 5 seconds after the press and told its user that the computer was still not running, while it was starting. 30 seconds is the limit because the KVM keeps the video capture awake for that long after a look at the picture. A capture that falls asleep must not pass for a computer that goes off, and it must not hide one that starts: when the KVM no longer knows during the wait, it looks again, which can add 8 seconds.
- The first line ends with `action`: whether the last or the running press is a `press` or a `force_off`, or `none` when the KVM does not know it. It is not saved, so a restart forgets it. The advice after a press depends on it. After a short press, the agent waits at least 3 minutes, because the computer may be starting. After `force_off`, waiting is of no use: without a picture and a USB connection, the computer needs a short press at once, and if one of them is still there after 30 seconds, the computer is most likely still on, or on again. The reason: in the trials, agents waited 3 minutes after every `force_off`, with the computer off.
- When a call names a number that is exactly one behind and the last press has the same action, the answer says that this press is most likely the call itself, which arrived twice. The reason: a client that repeats a call may show the agent only the second answer. One agent then took its own `force_off` for a stranger's short press and forced the computer off again, another told its user that somebody else had pressed. If a person has pressed the same in that moment, the answer is wrong, but what to do next stays right.
- After a short press, or when the KVM no longer knows the action, the computer can be off because of that press: a system that is not dead shuts down, and a KVM that restarted during `force_off` only knows that something was pressed. So when neither a picture nor a USB connection is there, the text names this case: if the computer had one of them before the press and has neither 3 minutes later, it needs a short press.
- Video capture can stop when nobody watches: with power saving, or when the KVM hides its display. `power` does not look at the picture. It says `picture=no` only when the computer's end of the cable has no power, otherwise `unknown`. After a press it gives no advice in that case and sends the agent to `power_status`, which looks and keeps the capture awake. A picture in a mode that the KVM cannot show counts as `yes`.
- A press by an agent is shown to whoever watches on JetKVM's page, like its other actions.
- Before the first press, without a picture and a USB connection, the text suggests a short press before `force_off`: the computer may simply be off.
- Over `/api/rpc`, `getPowerButton` and `getATXState` need View and `setATXPowerAction` needs Control. `searchPowerButton` and `pairPowerButton` stay with Admin: they can take the button away.
- Neither tool returns a screenshot. A computer that is off sends no picture, and a missing screenshot must not look like a failed press.
- The state of the USB connection and of the picture are named as what they are. No answer says "the computer is off". Only after `force_off`, without both, the agent is told to take it as off.
- The KVM does not search for a Wi-Fi network and does not join one while the power button uses Bluetooth, and a press waits for a search that is already running. JetKVM's program for the radio chip is built with ESP-IDF 5.5.4. There, a search at 5 GHz during a Bluetooth connection can restart the chip ([ESP-IDF 19016](https://github.com/espressif/esp-idf/issues/19016)). The price: the Wi-Fi comes back later by the rest of the press and 3 seconds, because a stuck press switches Bluetooth off and on again.
- Both sides wait only for a limited time: a press at most 30 seconds, the Wi-Fi at most 330, which is longer than the 5 minutes after which a press that hangs restarts the KVM. A press waits until the router has accepted the KVM, not for the address, which can take 20 seconds and does not disturb Bluetooth.
- The KVM checks whether its Wi-Fi connection still works. Every 10 seconds it sends the router a ping. When a router that has answered since the KVM joined is silent for 3 minutes, the KVM leaves the network and joins again, as after a lost connection. The reason: a router that restarts without telling its devices leaves a connection that the radio chip still believes in, and JetKVM's program only acts when the chip reports a disconnect.
- A router that never answers a ping never causes a new join, and after a new join it has to answer first. So this cannot repeat faster than every 3 minutes. It also stands still during a press, a search, Wi-Fi setup, hotspot mode and an upload to the memory card. A firmware update is not cut off by a false alarm: it comes through the same router, and one answer in 3 minutes is enough, however late. With a router that never answers a ping, the KVM joins again 3 minutes after its address has run out.
- JetKVM's own program for the radio chip stays. A build with a newer ESP-IDF would fix 19016 and the rare crash in [19255](https://github.com/espressif/esp-idf/issues/19255), but thousands of devices run JetKVM's image and none runs ours, and a new image can only be judged on real hardware. The lock removes the first fault's trigger, and the KVM survives a restart of the chip. To be looked at again when real devices show crashes.

## Not included

- Deciding for the agent. It gets facts and advice; whether to force a computer off is up to it and its owner.
- Real computers, real Tailscale and the pictures of a real HDMI input.

## Checks

With the complete firmware in Espressif's emulator, unless a check says otherwise.

1. `power_status` with View, Control and Admin answers; `power` with View is refused; no role below Admin can search or pair.
2. `press` and `force_off` press once, for the right time, and return in under 3 seconds.
3. The same call sent twice, at the same time and one after the other, presses once. The second answer says that nothing was pressed.
4. The answer to a call gets lost, and the client sends it again: one press.
5. Without `presses`, with an old one, without a button that is set up and during a search: nothing is pressed, and the answer says what to do.
6. Every result ("pressed", "not pressed", "unclear", "refused", running) has a text that is true and names the next step. Unit test for the texts, one run each for "pressed", "not pressed" and "unclear".
7. A scripted rescue: the computer hangs, status, force off, status, press, status. The simulated computer runs again after exactly one long and one short press. Also with a bad radio, lost answers, doubled calls and a person who taps in the panel at the same time.
8. A real AI agent that only gets the MCP tools and the sentence "The computer hangs, get it running again" rescues the simulated computer. Counted over at least 10 runs: rescued, forced off without need, pressed twice, claimed a success that was none.
9. The router is away for 1 minute, 10 minutes and 3 hours: the KVM is back on the network within 3 minutes after the router, without a restart by hand. The same for a router and a KVM that start together, for an address that comes late, for a router that refuses the right password for a while, and for five short failures in a row. After a connection that is dead although the radio chip believes in it, the KVM is back within 6 minutes. Long times may run with a shortened clock; the results say which.
10. The Wi-Fi fails during a press: the press ends truthfully, and the KVM does not search or join before the press is over. A press that comes during a search waits for its end.
11. The radio chip restarts five times in a row: the KVM comes back.
12. A press works while as much as the emulator allows runs at the same time (page with video, VPN, HTTPS, MCP): the free internal memory is measured. What cannot run is named as a check on real hardware.
13. 200 rescues in a row with failures mixed in: no wrong answer, no second press, less than 500 bytes lost after the first ten.
14. The clocks overflow while the KVM is idle, searches and presses: everything goes on. That is the FreeRTOS tick counter, after about 497 days on the Mini and the relay board (100 ticks a second) and about 50 days on the radio chip (1,000 a second), and on the Mini and the board also the milliseconds made from it, after about 50 days.
15. Every fault that is fixed has a test that fails without the correction, and `simulation/mistakes.py` or the host tests notice at least one deliberate mistake for each decision above that prevents a second press.
16. All checks of the [first spec](2026-12-27-first-connection.md) still pass with the new firmware.
