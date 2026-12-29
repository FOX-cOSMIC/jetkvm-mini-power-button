# Power button for the JetKVM Mini W

Lets a [JetKVM Mini W](https://github.com/jetkvm/mini) press the power button of the computer it is attached to, over Bluetooth: a short press to switch it on, or 11 seconds to force it off. A small relay board on the mainboard's power pins does the pressing, or a SwitchBot Bot stuck next to the button. A person does it in the KVM's web page, an [AI agent](#let-an-ai-agent-restart-the-computer) through its MCP server.

> [!WARNING]
> **Nothing here has run on real hardware yet.** Everything was tested in simulations only, some of them with the complete firmware in Espressif's emulator. Measure the relay with a multimeter before you connect a mainboard, and read [Check first on real hardware](#check-first-on-real-hardware).
>
> This is not a JetKVM project, and JetKVM does not support it.

![The power panel on a phone: search, found devices, paired](docs/images/panel.png)

## What you need

| | For what | Notes |
|---|---|---|
| JetKVM Mini **W** | the KVM | only the Wi-Fi version has the radio chip |
| M5Stack NanoC6 and Unit Relay | computers with free power pins on the mainboard | an ESP32-C6 with a relay on pin G2; the pins can be changed in `menuconfig` for other ESP32-C6 boards, which nobody has tried. Not the 4-Relay unit and not a solid-state relay |
| SwitchBot Bot | computers whose button must be pressed from outside, such as a Mac mini | the classic one with a CR2 battery, not "Bot Rechargeable"; without a password. It must tell its hold time. If pairing ends with "the finger reported an error", update its firmware in the SwitchBot app. The Mac mini of 2024 has its button underneath |
| A 5 V supply of its own, always on | the KVM (port EXT) and the board | a computer that is off may give no power on its USB ports |

One KVM presses one button.

## Connect the relay

1. Computer off and unplugged. Find the two pins for the power button on the mainboard, usually marked `PWR_SW`.
2. Put the relay's **COM** and **NO** on these two pins, never **NC**: that contact is closed while the relay rests, and the computer would see a button that is held all the time. Some shops call the contacts COM, ON and OFF; use ON then, never OFF. Measure before you connect a computer: with the board powered and at rest, the two contacts you use must not be connected. The case's own button can stay connected beside it.
3. Give the board its own supply, not a USB port of a computer: a program there could put it into download mode. Plug it in first and hold its button only afterwards: held while you plug it in, the same button starts the download mode.

## Pair

1. Open the KVM's page, then the extensions menu, and load the power panel. Tap **Find button**. The KVM listens for 2 minutes.
2. Relay board: hold its button for 3 seconds until it blinks. SwitchBot Bot: close the SwitchBot app.
3. Tap **Pair** next to the device.

"Paired" means that both sides have stored it. There is nothing to repeat after a power cut. Only a factory reset of the KVM deletes the pairing; a relay board then needs somebody at its button again. The KVM connects anew for every press and is not connected in between.

A SwitchBot Bot in reach can be paired by any KVM, and its address is the only thing that tells two of them apart. So pair and try one after the other.

## Let an AI agent restart the computer

JetKVM's firmware has an MCP server for AI agents: screenshots, keyboard, mouse, disk images. With this project, an agent can also use the power button, so it can bring back a computer that hangs while nobody is near it.

1. In the KVM's page under **Settings > Agents and API**, allow access and create a token with the role **Control**. That is enough for pressing. Searching, pairing and settings need Admin.
2. Give your agent the MCP server `http://<address of the KVM>/api/mcp` with the header `Authorization: Bearer <token>`. From outside your home, use the KVM's Tailscale or WireGuard address.
3. Tell the agent beforehand whether it may force the computer off. That loses unsaved data, so some agents ask first, and then nothing happens until somebody answers.

The agent has two tools for this. `power_status` says how the last press ended, how long ago that was, whether the computer sends a picture and what its USB connection does. With `wait` it answers as soon as something changes, because an agent has no clock of its own. `power` with `press` or `force_off` presses. It needs the number of presses that `power_status` gave, so a call that arrives twice presses once. Every answer says what it means and what to do next.

The KVM does not decide for the agent. It names what it can see, and a missing picture or USB connection alone does not prove that a computer is off. Only when both are gone after `force_off`, it tells the agent to take the computer as off and to press. [JetKVM's API document](https://github.com/jetkvm/mini/blob/main/docs/api.md) describes the server; the patch adds the part about the power button.

## Build

You need git, CMake, Ninja, Python 3.11 or newer and Node.js 22, and about 15 GB of space. A fresh Debian or Ubuntu also needs `apt install python3-venv curl build-essential patch rsync libusb-1.0-0`. The simulations, not the programs for the real devices, also need the libraries of QEMU, which the script does not install:

- Debian, Ubuntu: `apt install libgcrypt20 libglib2.0-0 libpixman-1-0 libsdl2-2.0-0 libslirp0`
- Mac: `brew install libgcrypt glib pixman sdl2 libslirp`

```sh
simulation/setup.sh mini
```

This fetches ESP-IDF 6.0.2 and [JetKVM's firmware](https://github.com/jetkvm/mini) at the commit this was made for, puts the power button in, and builds both programs in `.work`. To do it by hand, check out JetKVM's commit `ccd40e0ede51eab755323f1fa23f27ce763f80f3`, run `jetkvm-mini/apply.sh <checkout>` and follow JetKVM's build instructions.

Flash the relay board:

```sh
export PB_WORK=$PWD/.work
. simulation/env.sh
idf.py -C firmware/relay-board -B .work/build/board-real -p <port> flash
```

Flash the Mini as JetKVM describes it, from `.work/mini/build-wifi`.

## How a press works

1. The KVM switches Bluetooth on and connects.
2. It reads the state of the board and sends the command with a press number and a signature. A random number of this connection goes into the signature.
3. The board stores the press number before it closes the relay. If the same number comes again, the board answers without pressing again.
4. The board measures the length of the press itself. If the link breaks, the relay still opens on time. A second timer opens it if the program hangs.
5. The KVM asks until the board says "done". It starts new attempts for up to 40 seconds, for a long press 51, and restarts Bluetooth if that hangs. The last attempt can take about 20 seconds more, and longer if the radio chip does not answer at all.
6. The result is "pressed", "not pressed", "unclear" or "refused".

A SwitchBot Bot knows no press numbers. Before every press, the KVM asks the Bot for its hold time. If that is not the right one, the KVM sets it, connects again and asks once more. If the Bot's answer to the press gets lost, the KVM reports "unclear" and repeats nothing. "Pressed" means here that the Bot has accepted the press and, for the long one, that the link held until the end. Nobody can tell whether its arm really hit the button: watch the power light.

If the KVM itself restarts during a press, it reports "unclear" afterwards. A result it already had is still there after a restart. The panel shows a result for ten minutes, counted again after a restart.

The specifications have the decisions, the limits and the checks: [the button](docs/specs/2026-12-27-first-connection.md) and [AI agents and the Wi-Fi](docs/specs/2026-12-28-agent-rescue.md).

## What was tested

[The results](docs/results.md) list every scenario with its counts. There are two simulations and a search:

- **Many trials with a bad radio.** The program of the relay board and the Bluetooth part of the KVM run on emulated ESP32-C3 chips in QEMU. Between them is a radio that loses packets, breaks links and carries strangers, with virtual radio chips from [Bumble](https://github.com/google/bumble).
- **The complete firmware.** [Espressif's emulator](https://github.com/espressif/esp-emulator) runs the unchanged images of the relay board (ESP32-C6) and of the Mini (ESP32-P4) with its radio chip (ESP32-C5), connected to an emulated Wi-Fi. Only the innermost Bluetooth part of the radio chips is replaced.
- **Every combination of faults.** `tests/run.sh` runs the same C files on your computer, without a chip, and tries every combination of up to two faults in every step: a message lost, late or repeated, a broken link, a failed save, a power cut. With `deep` it tries up to three.

Run them:

```sh
tests/run.sh                             # 2 to 5 minutes, needs ESP-IDF 6.0.2 (simulation/setup.sh fetches it)
tests/run.sh deep                        # 15 to 25 minutes
simulation/setup.sh                      # about 5 GB
simulation/pairing_groups.sh a           # one group of scenarios, a to s
simulation/all_groups.sh                 # everything, a good hour
simulation/setup.sh mini esp-emu         # the complete firmware as well; not on a Mac with an Intel chip
.work/venv/bin/python simulation/esp-emu/real.py relay_quiet 1   # one scenario with it
simulation/esp-emu/all.sh                # all of them, about two and a half hours; all.sh 1, 2 and 3 are its parts
.work/venv/bin/python simulation/esp-emu/ai_agent.py ai_rescue 1 # a real AI agent; needs the command `claude` with an account and uses up some of its limit
.work/venv/bin/python simulation/mistakes.py build   # deliberate mistakes that the tests must notice
.work/venv/bin/python simulation/mistakes.py run
```

Every script ends with 0 only if everything has passed. While `all.sh` lets routers fail and clocks overflow, the emulator's debugger port is open to your local network: run this at home, not in a public Wi-Fi. The test of the panel on a simulated phone runs in a browser; the first lines of [`phonetest.mjs`](jetkvm-mini/phone-test/phonetest.mjs) say how.

## Check first on real hardware

In this order, each step before the next:

1. The relay without a computer: plug the board in, reset it, let its supply sag, flash it, 20 to 50 times each. The contact must never close. Then measure how long it closes for both kinds of press.
2. On the Mini: Bluetooth on and off 200 times while video runs over Wi-Fi, and once right after setting up Wi-Fi over Bluetooth. The log line of every press shows the free internal memory (`internal`, `least`); it must stay above 48 KB. JetKVM's firmware uses Bluetooth only to set up Wi-Fi. The ESP32-C5 is known to crash during long scans; that is fixed only in ESP-IDF 5.5.6 and 6.1.1.
3. The Bot on a loose switch: when it answers, 11 seconds with the link kept and with the link cut, 50 connections in a row.
4. A real computer with somebody beside it: shut down, wait 10 minutes, switch on, force off. For a Bot, whether its force and position are right.
5. 100 presses with video, at 2.4 GHz and at 5 GHz.
6. The Wi-Fi, at 2.4 GHz and at 5 GHz, several times each: switch the router off for some minutes, restart it, and switch it off in the middle of a press. The KVM must come back by itself every time, at the latest after about 6 minutes. Then search for networks in its settings while it is connected, and see whether the page still answers: in the emulator it often lost its connection over that.
7. An AI agent with a real computer that really hangs, and somebody beside it. The emulator has no picture of a computer, so nobody has seen yet what `picture=yes` and a screenshot do while a computer hangs, starts or is off.
8. Two weeks without touching it. The Unit Relay is made for 3 A, and a power button carries far less than 1 mA. Relay contacts can get unreliable at such small currents, so watch whether every click also reaches the computer. If you have more boards, build them in only after these two weeks.

## Good to know

- The program of the relay board can only be changed with a USB cable, so somebody has to go there. Keep the image you flashed, and try every new version of the KVM's firmware with a board that has the same image before you put it on a KVM far away.
- From outside your home, open the KVM's own page through a VPN: JetKVM's firmware brings Tailscale and WireGuard. The page of JetKVM's cloud comes from JetKVM and only knows their old power panel. A press should work from there as well, but it cannot set up the button and does not show the result. Nobody has tried it.
- For a KVM far away, use a Wi-Fi that shows its name. With a hidden one, somebody reported that the Mini does not come back after a failure ([jetkvm/mini 228](https://github.com/jetkvm/mini/issues/228)).
- If you reach the KVM through Tailscale, switch the key expiry off for it in Tailscale's admin console. By default, a device has to be signed in again after 180 days and is [no longer reachable](https://tailscale.com/docs/features/access-control/key-expiry) if nobody does that.
- The KVM asks its router every 10 seconds whether it is still there. If a router that has answered before stays silent for 3 minutes, the KVM leaves the Wi-Fi and joins it again. If only the router is down and your Wi-Fi comes from another device, the KVM cannot be reached until the router is back, also from inside your home. JetKVM's own firmware waits for the radio chip to report the loss, which in the emulator sometimes never happened.
- While the button uses Bluetooth, the KVM neither searches for a Wi-Fi nor joins one. So after a failure during a press, it comes back later by the rest of the press and 3 seconds. The reason is a fault in the radio chip's program ([ESP-IDF 19016](https://github.com/espressif/esp-idf/issues/19016)): it can restart when it searches at 5 GHz during a Bluetooth connection.
- The KVM works on one API call at a time. While one agent waits for a change with `wait`, up to 30 seconds, the calls of others wait too. The MCP client must allow a call to take longer than that.
- Scripts that call `setATXPowerAction` over `/api/rpc` have to send `presses`, the number from `getPowerButton`. Without it, the KVM does not press.
- This firmware switches JetKVM's automatic updates off at every start. If you update by hand, you get JetKVM's firmware back and lose the power button.
- With its default setting (TinyCrypt), ESP-IDF 6.0.2 calculates the shared key wrongly on the Mini's chip, and pairing fails. That is why `sdkconfig.wifi.defaults` has `CONFIG_BT_NIMBLE_CRYPTO_STACK_MBEDTLS=y`.
- Five patches fix faults in other people's code that the tests ran into. Both builds put those for ESP-IDF 6.0.2 into your ESP-IDF folder.
  - [`nimble-hci-timeout`](jetkvm-mini/patches/esp-idf-6.0.2-nimble-hci-timeout.patch): when the radio chip left one command unanswered, NimBLE locked up for ever.
  - [`nimble-host-timer-lifetime`](jetkvm-mini/patches/esp-idf-6.0.2-nimble-host-timer-lifetime.patch): when Bluetooth was switched off, NimBLE freed a timer that its own task could still be using on the other processor core. The Mini crashed after about one search in ten. Only the complete firmware in Espressif's emulator showed this, because the chip in the other simulation has one core.
  - [`nvs-blob-power-cut`](jetkvm-mini/patches/esp-idf-6.0.2-nvs-blob-power-cut.patch): a power cut at the wrong moment while a value was being saved lost the old value too, and with it the key or the number of the last press ([ESP-IDF 19212](https://github.com/espressif/esp-idf/issues/19212)).
  - [`rpc-own-response`](jetkvm-mini/patches/esp_hosted-2.12.3-rpc-own-response.patch): two tasks of the Mini that asked the radio chip at the same time got each other's answer. JetKVM's own firmware then sometimes starts without a network address, too.
  - [`hci-rx-guard`](jetkvm-mini/patches/esp_hosted-2.12.3-hci-rx-guard.patch): a Bluetooth packet that came after Bluetooth was switched off went into freed memory. Espressif fixed this in a later version.
- NimBLE waits 20 seconds for every answer of the radio chip. If that chip stays silent, the message takes up to about two and a half minutes. A press that is not over after 5 minutes restarts the KVM.
- The KVM also restarts itself when its radio chip has not answered for a minute, even in the middle of a press, and ten minutes after a start at which that chip did not start. If the part of the program that watches this is held up itself, another one restarts the KVM after 3 minutes. JetKVM's own firmware stayed off the network for good in the emulator when that chip alone had restarted. After a restart of this kind, the Mini reads its flash in the slower of its two modes until the next normal restart, because JetKVM's firmware takes it for a crash.
- The relay board restarts itself when Bluetooth does not work for 40 seconds, and once a day when nothing is going on. It never does that during a press, unless its own program hangs; then the restart opens the relay.
- Nobody notices by itself that the board has no power or the Bot's battery is empty. Press once in a while, or look at the battery level in the panel after a press.
- The power light in the panel shows the state of the USB connection. A computer that sleeps may look as if it were off.

## What is where

| Folder | Contents |
|---|---|
| `firmware/components/pb_proto` | the messages between KVM and board |
| `firmware/components/pb_board`, `firmware/relay-board` | the program of the relay board |
| `firmware/components/pb_client` | searching, pairing and pressing over Bluetooth |
| `firmware/components/jetkvm_power_button` | what the KVM remembers and what the power panel asks for |
| `jetkvm-mini` | the changes to JetKVM's firmware, and a test of the panel on a simulated phone |
| `simulation` | both simulations |
| `tests` | the search through all combinations of faults, and power cuts while the flash is written |

## Licence

[MIT](LICENSE). `jetkvm-mini/power-button.patch` changes JetKVM's firmware (MIT, Copyright 2026 JetKVM). The five patches in `jetkvm-mini/patches` and `simulation/nimble-uart.patch` change code from ESP-IDF, Apache NimBLE and ESP-Hosted and are under the [Apache License 2.0](LICENSE-APACHE).
