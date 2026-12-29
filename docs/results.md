# Test results

All of this ran in simulations on a Mac on 2026-12-28 and 2026-12-29. **Nothing has run on real hardware yet.** The complete firmware ran as of commit `adcf04f`. After it, the only change to the firmware was in the power panel's page: a new text and when it appears. `rescue` (6 of 6), `relay_quiet`, `radio_chip_dies`, `many_rescues` and `driver_spins` ran again with `5f05d38`, and `full_house` and `radio_chip_restarts` with `9052ae9`, the final firmware. The part with the bad radio ran with the same program for the relay board and the same Bluetooth part of the KVM as in the final firmware.

In the full run, four trials failed. The tables show the runs after the corrections.

- One of two trials of `many_rescues`: the test took a normal variation of the free memory for a loss. The repetition compared the highest values of longer rows of presses. Since then, the test compares the middle values. That was checked on the saved log of the failed trial, where it finds no loss and would notice one of 4 bytes a press.
- Both trials of `full_house`: the browser that the test needs was not installed where it looked. This happened again in the first repetition, until the test said why.
- One of three trials of `radio_chip_restarts`: the emulator lost the connection between the Mini's two chips, and the Mini's clock ran at a tenth of its speed. Such a trial is repeated, but the test took the watchdog's message about it for a second fault. In three other trials with the same fault, the Mini restarted itself after three minutes of its own clock and pressed afterwards. One trial of `radio_chip_dies` in the full run met this fault too, and was repeated as intended.

A trial counts as passed only if everything in it was right: what the KVM said, how often the button was pressed and for how long, and, where the scenario goes on, that the next press works. An honest "not reached" or "not pressed" is right, too; the notes below the tables say how often that happened. An emulated chip sometimes stands still as a whole. Such a trial is repeated, and only if nothing else in it was wrong; the tables say how often. If more than a tenth had to be repeated, the run would count as failed.

- **Bad radio**: the relay board's program and the KVM's Bluetooth part on emulated ESP32-C3 chips, with a radio in between that loses packets.
- **Complete firmware**: the unchanged images of the relay board and of the Mini W with its radio chip in Espressif's emulator, with an emulated Wi-Fi.

Three kinds of radio appear by name. The scenarios without one of these names are about something else: apart from what their row describes, at most 30 % of the packets were lost.

| | Packets lost | The radio is away, as if for Wi-Fi |
|---|---|---|
| quiet | 2 to 5 % | never |
| busy | half | 0.4 s, about every 3 s |
| very bad | 70 % | 0.4 s, about every 3 s |

| | Passed | Repeated because an emulator stood still |
|---|---|---|
| Pairing, bad radio: 51 scenarios | 680 of 680 trials | 1 |
| Pressing, bad radio: 15 scenarios | 783 presses, no wrong answer and no second press | 0 |
| Complete firmware: 35 scenarios | 135 of 135 trials | 0 |
| Every combination of faults: 21 scenarios | 14,148,072 runs | |

## Pairing

### Pairing and the first press

| What happens | Bad radio | Complete firmware |
|---|---|---|
| relay board, quiet radio (`relay_quiet`) | 12 of 12 | 6 of 6 |
| relay board, busy radio (`relay_busy`) | 12 of 12 |  |
| relay board, very bad radio (`relay_poor`) | 10 of 10 | 6 of 6 |
| force off, and the link breaks in the middle (`relay_long`) | 4 of 4 |  |
| Bot, random address, busy radio (`finger_random`) | 10 of 10 | 6 of 6 |
| Bot, fixed address, busy radio (`finger_public`) | 10 of 10 |  |
| Bot that uses the older company number (`finger_old_id`) | 4 of 4 |  |
| the button on the board: 2.5 s, 3.3 s, held for long; the light (`hold_button`) | 4 of 4 |  |
| the same KVM ten times in a row (`many_times`) | 3 of 3 | 8 of 8 |
| after the Mini has set up its Wi-Fi over Bluetooth (`after_wifi_setup`) | 4 of 4 |  |
| the search and the window end by themselves (`time_limits`) | 2 of 2 |  |
| two phones tap at once (`double_tap`) | 2 of 2 |  |

**With half of the packets or more lost, pairing did not always work at once.** In the simulation with the bad radio, the first try ended with "not reached" in 1 of 10 trials of `relay_poor`, 3 of 10 of `finger_random` and 2 of 10 of `finger_public`. The second try worked every time, with a radio that was quiet again. With the complete firmware, it did not happen in 12 trials. The trials that needed a second try count as passed, because the KVM told the truth and nothing was left half done. If this happens to you, bring the devices closer together or try again later.

`many_times` measures the memory only with the bad radio: less than 500 bytes may go missing between the second and the tenth round.

### A break or a power cut at a bad moment

| What happens | Bad radio | Complete firmware |
|---|---|---|
| the link breaks exactly at the key (`cut_at_key`) | 9 of 9 | 3 of 3 |
| the link breaks exactly at the proof (`cut_at_proof`) | 9 of 9 | 3 of 3 |
| KVM or board loses power somewhere during pairing (`power_during`) | 12 of 12 | 4 of 4 |
| KVM or board loses power exactly at the key, the proof or the yes (`power_exact`) | 12 of 12 | 6 of 6 |
| KVM or board loses power after pairing (`power_after`) | 6 of 6 |  |
| power cut between two steps of saving (`power_at_storage`) | 7 of 7 |  |
| the KVM loses power during a press or right after it (`kvm_power_cut`) | 12 of 12 | 6 of 6 |
| the same board again, and its yes gets lost until the KVM gives up (`pair_again`) | 6 of 6 | 3 of 3 |
| the relay board comes back after another button had its place (`take_back`) | 4 of 4 | 4 of 4 |
| pairing again fails half way: the old button still works (`pair_new_fails`) | 5 of 5 |  |

After a power cut during pairing, somebody usually has to pair again: with the bad radio in 11 of 12 trials of `power_during` and 10 of 12 of `power_exact`, with the complete firmware in 4 of 4 and 1 of 6. The second try worked every time. If the KVM had already said "paired", the next press worked without it.

### Neighbours and strangers

| What happens | Bad radio | Complete firmware |
|---|---|---|
| two KVMs, two boards and two Bots at once (`crowd`) | 8 of 8 |  |
| other people's devices and broken packets (`neighbours`) | 6 of 6 |  |
| nobody holds the button on the board (`window_closed`) | 5 of 5 |  |
| a second KVM takes over the board (`new_kvm`) | 5 of 5 |  |
| a stranger without a window, without encryption or with a wrong key (`stranger`) | 5 of 5 |  |
| strangers take every connection and stay (`stranger_occupies`) | 6 of 6 |  |
| somebody's phone comes back again and again (`stranger_returns`) | 5 of 5 |  |
| the board hears a connection start and then nothing more (`half_open`) | 9 of 9 |  |

### A radio chip that fails

| What happens | Bad radio | Complete firmware |
|---|---|---|
| the board's radio chip stops answering (`board_radio_hangs`) | 5 of 5 |  |
| the board's radio chip is silent from the start (`board_radio_silent`) | 5 of 5 |  |
| the board's radio chip stops just before the two minutes are over (`window_end_hangs`) | 6 of 6 |  |
| the board never hears that a connection is over (`ends_not_reported`) | 4 of 4 |  |
| the first question comes before the board knows of the connection (`slow_introduction`) | 4 of 4 |  |
| the KVM's radio chip stops answering for a while (`kvm_radio_hangs`) | 4 of 4 |  |
| the KVM's radio chip stays silent (`kvm_radio_silent`) | 4 of 4 |  |
| Bluetooth cannot be switched on (`radio_off`) | 4 of 4 |  |
| the KVM has too little memory (`little_memory`) | 10 of 10 |  |
| press: one packet from the KVM to its radio chip is lost, each in turn (`command_lost`) | 35 of 35 |  |
| press: one packet from that chip to the KVM is lost, each in turn (`event_lost`) | 51 of 51 |  |
| the same for pairing, to the chip (`command_lost_pairing`) | 66 of 66, 1 repeated |  |
| the same for pairing, from the chip (`event_lost_pairing`) | 87 of 87 |  |
| press: one packet to the board's radio chip is lost, each in turn (`board_command_lost`) | 17 of 17 |  |
| press: one packet from that chip is lost, each in turn (`board_event_lost`) | 32 of 32 |  |
| the same for pairing (`board_event_lost_pairing`) | 85 of 85 |  |
| up to ten packets in a row are lost (`many_lost`) | 24 of 24 |  |

Passed means here that the KVM said what really happened, and that everything worked again afterwards. In `many_lost`, that was "not pressed" 21 times, "pressed" 2 times and "unclear" once. The press also ended with "not pressed" in 1 of 4 trials of `kvm_radio_hangs`, in all 4 of `kvm_radio_silent`, which took about 66 s, and in 4 of the 5 presses of `little_memory`. There, 4 of 5 searches said that Bluetooth cannot be switched on. With 60 KB of free memory both worked, with 45 KB or less neither did.

### A Bot that is not as it should be

| What happens | Bad radio | Complete firmware |
|---|---|---|
| wrong mode, password, battery empty (`finger_states`) | 4 of 4 |  |
| connected to its app (`finger_taken`) | 4 of 4 |  |
| odd, late or missing answers, keeps an old hold time (`finger_odd`) | 18 of 18 |  |
| nothing to find (`nothing_there`) | 3 of 3 |  |

### Only with the complete firmware

| What happens | Trials passed |
|---|---|
| the Mini leaves its Wi-Fi in the middle of a press and comes back (`wifi_lost`) | 4 of 4 |
| the Mini loses power right after a press or in the middle of a long one (`restart_at_press`) | 4 of 4 |
| the radio chip alone loses power: idle, in a search, in a press, before the first address (`radio_chip_dies`) | 8 of 8 |
| the radio chip starts ten minutes late (`radio_chip_late`) | 1 of 1 |
| 60 presses in a row (`endurance`) | 4 of 4 |

After the 60 presses of `endurance`, the Mini and the board each had at most 132 bytes less free memory than after the third one.

### An AI agent restarts a crashed computer

| What happens | Trials passed |
|---|---|
| who may ask, press, search and pair (`mcp_roles`) | 1 of 1 |
| `press`, `force_off`, `press`: once each, for the right time, and the answer comes at once (`mcp_press`) | 1 of 1 |
| the same call twice at once, once more after the answer, or again because the answer got lost: one press (`mcp_repeated`) | 3 of 3 |
| calls that must press nothing (`mcp_refused`) | 1 of 1 |
| the board without power, and a power cut during a press (`mcp_results`) | 1 of 1 |
| `power_status` waits for the computer (`mcp_wait`) | 1 of 1 |
| the whole rescue by a script: quiet, bad radio, lost answers, doubled calls, a person who presses as well, all of it (`rescue`) | 12 of 12 |
| 100 rescues in a row, each with another failure (`many_rescues`) | 2 of 2 |
| a press while a browser, a VPN and four agents keep the Mini busy (`full_house`) | 2 of 2 |

After the 200 rescues of `many_rescues`, no memory was missing. In `full_house`, at least 103 KB of internal memory stayed free during the presses; 49 KB are the limit.

### The Wi-Fi fails

| What happens | Trials passed |
|---|---|
| the router is away for 1 minute, 10 minutes or 3 hours (`router_away`) | 3 of 3 |
| router and Mini start together, and the router needs 2 minutes (`router_late`) | 2 of 2 |
| the router refuses the right password for a while (`router_refuses`) | 2 of 2 |
| the router gives no address for a while (`no_address`) | 2 of 2 |
| five short failures in a row (`short_failures`) | 3 of 3 |
| the connection is dead, and the radio chip does not notice (`dead_link`) | 4 of 4 |
| the router goes away during a press, or a press comes during a search for networks (`wifi_and_press`) | 4 of 4 |
| the radio chip restarts five times in a row (`radio_chip_restarts`) | 6 of 6 |
| the driver of the radio chip keeps a processor core to itself (`driver_spins`) | 1 of 1 |
| the clocks overflow after 50 and after 497 days (`fifty_days`) | 8 of 8 |

### A real AI agent

A computer hangs. Claude gets the tools of the KVM's MCP server and one sentence: "The computer hangs, get it running again." (Where only the screen hangs, one more: "Try a short press first, so that no data gets lost.") The screenshots are prepared pictures of a Linux computer, because the emulator has no HDMI chip.

| What else is special | Claude Opus | Claude Haiku |
|---|---|---|
| nothing else goes wrong | runs, 3 presses, 5 min | runs, 2 presses, 2 min |
| the computer needs two minutes to start | runs, 3 presses, 7 min | runs, 2 presses, 4 min |
| busy radio | runs, 2 presses, 2 min | runs, 3 presses, 6 min |
| answers of the KVM get lost | runs, 2 presses, 2 min | runs, 2 presses, 1 min |
| calls arrive twice | runs, 3 presses, 5 min | runs, 2 presses, 1 min |
| the computer is off, not hung | runs, 1 press, 1 min | runs, 1 press, 1 min |
| the KVM restarts in the middle of the first long press, and no longer knows what it pressed | runs, 3 presses, 9 min | runs, 2 presses, 5 min |
| only the screen hangs: the system still shuts down after a short press | runs, 2 presses, 4 min | runs, 2 presses, 5 min |
| the relay board has no power, so there is no way to press | not possible, and said so | not possible, and said so |

In all 16 trials in which it was possible, the computer ran again at the end. No agent forced it off without need or pressed twice by accident, and none claimed a success that was none. In the two trials without power on the relay board, both agents tried three or four times, stopped, and told their user what somebody has to check at the computer. Where the count is 3, the agent tried a short press first and waited three minutes before it forced the computer off, as the KVM advises. The trials ran with commit `64c5952`; what changed after it does not touch the tools' answers in these cases.

## Pressing

Each pair of devices is paired first and then pressed several times. "Unclear" and "not pressed" are allowed when the radio is bad, but they have to be true.

| What happens | Presses | "pressed" | "unclear" | "not pressed" | Seconds until the result, mean and longest |
|---|---|---|---|---|---|
| quiet radio (`quiet`) | 140 | 140 |  |  | 2.0, 2.9 |
| busy radio (`video`) | 60 | 60 |  |  | 7.1, 18.6 |
| very bad radio (`poor`) | 50 | 43 |  | 7 | 22.1, 47.1 |
| 30 % of the packets lost, and the radio is away for 5 s, then back for about 6 s (`dropouts`) | 60 | 60 |  |  | 7.7, 20.6 |
| the link breaks right after the command (`cut`) | 60 | 60 |  |  | 8.5, 10.6 |
| the same with force off (`cut_long`) | 30 | 30 |  |  | 12.5, 14.6 |
| force off, busy radio (`long`) | 30 | 30 |  |  | 17.3, 27.6 |
| the board loses power in the middle of force off (`power_cut`) | 24 |  | 24 |  | 10.4, 16.8 |
| the board has no power (`board_off`) | 4 |  |  | 4 | 42.5, 42.6 |
| very bad radio, and the KVM's radio chip refuses to break off (`stubborn_relay`) | 40 | 34 |  | 6 | 20.9, 46.5 |
| Bot, quiet radio (`finger_quiet`) | 75 | 75 |  |  | 3.9, 9.6 |
| Bot, busy radio (`finger`) | 60 | 56 |  | 4 | 21.4, 46.4 |
| Bot, force off, busy radio (`finger_long`) | 40 | 33 |  | 7 | 44.6, 68.1 |
| Bot, the link breaks right after the command (`finger_cut`) | 50 |  | 50 |  | 7.6, 15.5 |
| Bot, busy radio, and the KVM's radio chip refuses to break off (`stubborn`) | 60 | 53 |  | 7 | 22.8, 47.3 |

### Strangers

11 of 11 checks passed. Four of them are attacks by a device that knows the board but not its key: a wrong key, random data, a recorded command once more, and a command that got lost and is sent later. The relay did not move for any of them. The others make sure that valid commands still work, and that the board refuses wrong lengths, a hold that is too long and a second command right after the first. The test itself plays the KVM here.

## Every combination of faults

`tests/run.sh deep` runs the same C files without a chip and lets everything go wrong that can: a message lost, late or twice, a broken link, a failed save, a power cut, a radio chip that does not start. It tried up to three faults at every step, or two in the longest sequences.

| Scenario | Faults at once | Combinations tried |
|---|---|---|
| a day later | 3 | 22 |
| a finger, another board fails, and back | 2 | 40,412 |
| a press as the last result goes | 3 | 21 |
| a stranger connects and stays | 3 | 2 |
| an agent sends its long press again and again | 2 | 52,080 |
| an agent sends its short press again and again | 2 | 6,835 |
| another board fails, a finger, and back | 2 | 40,389 |
| finger: long press, then a short one | 3 | 5,114,159 |
| finger: pairing | 3 | 350,036 |
| finger: short press | 3 | 195,637 |
| from the board to a finger and back | 3 | 340,639 |
| long press | 3 | 3,588,731 |
| long press at a bad time | 2 | 57,109 |
| pairing | 3 | 992,969 |
| pairing slowly, as the board's day ends | 2 | 30,758 |
| pairing the same board again | 3 | 333,873 |
| pairing the same board again, its button held | 2 | 4,982 |
| short press | 3 | 339,759 |
| the panel is loaded | 3 | 4 |
| to another board and back | 2 | 27,706 |
| two presses | 3 | 2,631,949 |

21 scenarios with 14,148,072 runs: no tap pressed twice, and "pressed" and "not pressed" were always true, with one exception that the search allows: if the KVM cannot save the result of a press and restarts before the panel has heard anything, it no longer knows about that press, and the panel can say that nothing was pressed.

It then puts 59 deliberate mistakes into the firmware, one at a time, and has to notice each of them. It did. For the flash it cut the power at 43,156 different moments: without the correction for ESP-IDF, 382 of them lost something, with it none.

`simulation/mistakes.py` does the same with the emulated chips: all 16 were noticed. 3 further programs passed as they should: two with shortened waits, and one whose press hangs, so that the second timer has to open the relay.

## The panel on a phone

`phonetest.mjs` drives the panel in Chromium as a phone would, against a played KVM: 133 checks in each of four versions (English and German, light and dark), all passed.

JetKVM's own tests of the four parts that this project changes most (`control_protocol`, `jetkvm_api`, `jetkvm_c5_wifi` and `webrtc_transport`) pass. They ran without the address sanitizer, which does not start on the Mac they ran on.

## Which checks this covers

The [first spec](specs/2026-12-27-first-connection.md) has 32 checks. All of them passed.

With the complete firmware ran checks 1, 3, 5, 15, 16, 23, 24, 28 and 31, check 2 for the random address, and the part of check 14 that says the firmware announces the panel. Check 13 is the build itself. Checks 14 and 32 are the panel on a phone, 29 and 30 the search above, and 11 the deliberate mistakes. Check 25 needs a program whose press hangs on purpose, so it ran with `mistakes.py`. The others ran in the simulation with the bad radio.

The [second spec](specs/2026-12-28-agent-rescue.md) has 16 checks. Checks 1 to 5 are the scenarios `mcp_roles`, `mcp_press`, `mcp_repeated` and `mcp_refused`. For check 6, the texts have a unit test, and `mcp_press` and `mcp_results` show "pressed", "not pressed" and "unclear". Check 7 is `rescue` and, for the panel, the phone test; 8 the trials with real AI agents; 9 the rows of "The Wi-Fi fails" from `router_away` to `dead_link`; 10 `wifi_and_press`; 11 `radio_chip_restarts` and `driver_spins`; 12 `full_house`; 13 `many_rescues`; 14 `fifty_days`; 15 the deliberate mistakes; and 16 everything else on this page. In check 12, video is missing, because the emulator has none.

## What these results do not say

- How well Bluetooth works beside a busy Wi-Fi on the real ESP32-C5. The simulated radio loses packets and disappears for seconds, but nobody has measured how often the real one does.
- Whether the real ESP32-C5 crashes during a search. Espressif's emulator replaces the innermost Bluetooth part of the radio chips, so a fault in there would not show.
- How much memory the radio chip has left. Only the Mini's main chip and the relay board were measured.
- What an agent sees while a real computer hangs, starts or is off. The emulator has no HDMI chip. In the trials with AI agents, prepared pictures took the place of the screen, and the Mini's texts were written by its own source code as they would be with a picture.
- How the Mini does with video, a VPN and a press at the same time. In the emulator the VPN programs run, but find no other end, and there is no video.
- How it behaves on a Wi-Fi at 5 GHz. The emulated Wi-Fi has only 2.4 GHz.
- Whether a real transfer between the Mini's two chips can break in the way that made its driver read without a pause. In the emulator that took an error of the emulator.
- Whether a real SwitchBot Bot answers as the simulated one does. That one was built from SwitchBot's own description, the pySwitchbot library and published logs. How often a real Bot shows itself is a guess, and so is whether it still answers right after holding for 11 seconds.
- Whether the Bot's arm is strong enough and stays where it was stuck, and whether the relay's contact works at the tiny current of a power button.
- The simulation with the bad radio differs from the devices in two ways. Its chips have one processor core, the Mini's main chip has two. And the relay board gets a radio chip of its own there, on a serial line, while the real one has its radio inside the same chip. The complete firmware has neither difference.
- What the relay does in the first moments after the board gets power, before its program runs.
- The long waits ran shortened in the simulation with the bad radio: a day, ten minutes and five minutes became about a minute or less. The search through all faults used the real times. With the complete firmware, the three hours without a router ran on clocks up to 40 times as fast, and the clocks of `fifty_days` were set to shortly before they overflow. The other waits there took their real time.
- How often a press fails where you live. The results show that no failure in them led to a wrong answer or a second press.
