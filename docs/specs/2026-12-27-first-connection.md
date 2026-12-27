# Pairing the KVM with its power button

## Goal

The owner sets up a relay board or a finger once, in the power panel of the Mini, without typing an address or a key and without another app. After that the KVM finds its button again, also after a power cut or a restart.

## How it goes

1. Tap "Find button" in the power panel. The KVM listens for 2 minutes and shows what it finds: the kind, the end of the address, the signal and, for a finger, the battery level.
2. For a relay board, hold its button for 3 seconds until it blinks. That opens a window of 2 minutes. Only then does the board accept a new key.
3. Tap the entry. For a relay board, the KVM makes a random key and sends it over an encrypted link. For a finger, asking for its state is enough; nothing is pressed.
4. The board stores the key only after the KVM has proved with a signed message that it has the key too. The KVM stores the button only after the board has said yes. If the link breaks in between, the KVM tries again by itself.

## Decisions

- The button on the board opens the window, not switching the board on. Otherwise a stranger could set a key of their own after every power cut.
- One button belongs to one KVM. If another KVM pairs with it, the old key is replaced and the old KVM is told "refused".
- When the same KVM pairs with the same board again, the key stays the same. The KVM stores a new key before it sends it. So a link that breaks at the wrong moment cannot destroy a pairing that works.
- The kind of address comes from the search.
- "Unload extension" only hides the panel. The pairing stays, because nobody can hold the button on the board from far away.
- The board has three places for connections and ends every connection after 20 to 25 seconds. Somebody's phone on one of them does not get in the way of the KVM.
- Every connection gets a random number of its own, also when its first question arrives before the board has heard about the connection. A recorded command is worthless once the connection is over.
- The board makes itself visible again every 5 seconds. It also sends a message through the queue of the Bluetooth program and expects it back. If Bluetooth stays away for 40 seconds all the same, the board restarts itself, but never during a press.
- Once a day, when nothing is going on, the board restarts itself as well: a radio chip that says yes to everything and sends nothing looks healthy from inside. The relay pin is held low during a restart.
- The board has no Wi-Fi and knows no Wake-on-LAN. A Wake-on-LAN packet carries no key, so every device on the same network could press.
- The second timer that opens the relay has to run before the relay closes. If it has to step in, the board restarts, and that press counts as interrupted.
- A forced shutdown takes 11 seconds, because some computers want 10.
- "Load extension" works even if the KVM cannot save it. With a flash that no longer takes anything, the owner still has to reach the button.
- The KVM empties the list of devices after pairing and when it presses. So a wrong tap cannot replace the button.
- The KVM keeps the key of the last relay board, also when a finger or another board has taken its place. That board is listed as ready and can be taken back without anybody at its button.
- The KVM writes "unclear" into its flash before it presses and the result over it afterwards. So a restart in the middle of a press ends in "unclear", and a restart right after it, for example because the computer that switches on disturbs the supply, still shows the result. It is deleted after ten minutes, counted again after a restart.
- The KVM presses even if it could not save "unclear". With a flash that no longer takes anything, the button would otherwise be dead, and somebody would have to go there. The price: after a restart in the middle of such a press, the panel can say that nothing happened.
- The KVM counts the presses it accepted and keeps the count in flash together with the result. The panel takes a result for its own only if the count has grown since the tap.
- Bluetooth has steps without a time limit. A search, a pairing or a press that is not over after 5 minutes restarts the KVM. So does a radio chip that has not answered for a minute, because the KVM would stay off the network. If that chip did not start at all, the KVM tries again after ten minutes.
- With less than 40 KB of free internal memory the KVM does not switch Bluetooth on and says "not pressed". NimBLE would crash the KVM instead.
- A finger presses only if it has just said that it will hold for the right time. If the time has to be changed first, the KVM connects anew and asks again, so that a late answer to the change cannot pass for the answer to the press. A finger that does not tell its hold time cannot be paired, and the KVM says that the finger reported an error. After the press command only its answers "busy", "battery" and "password needed" count as "did not move"; everything else but "ok" is "unclear". For the long press the KVM keeps the link until the arm must be up again, and says "pressed" only if the finger still answers then.
- Faults in ESP-IDF and in Espressif's driver for the radio chip are fixed with five small patches, see the README.
- The power button sets its own Bluetooth options before every use. Otherwise the Mini's Wi-Fi setup leaves its own behind, and pairing fails.
- This firmware switches JetKVM's automatic updates off and warns before an update by hand, because an update would remove the button.
- The panel keeps a tap in mind also while the connection is gone, the panel closed or the page loaded again. A page that has not heard from the KVM for five seconds asks it for the number of presses before it sends a tap. So the result of an earlier press, also by somebody else, does not pass for the answer to a tap that got lost.
- The Power button in the panel reacts to a finger and to a mouse, not to a keyboard. A second way to press could press twice.
- The panel sends a press only while the finger is on the button, locks the button from the tap to the result, and never repeats a tap by itself.

## Not included

- The password of a SwitchBot Bot, and more than one button on one KVM.
- Protection against somebody who actively sits between the two devices during the 2 minutes.
- Protection against a device that pretends to be the board. It can make the KVM report "pressed", but it cannot press anything.
- Protection against jamming, and against somebody who takes all three places of the board again and again.

## Checks

Checks 1 to 12 and 15 to 30 run in the simulation, with the code that goes into the devices. `docs/results.md` holds the counts, and says which checks also ran with the complete real firmware in Espressif's emulator.

1. Pair a relay board and press, with a quiet and with a heavily disturbed radio.
2. Pair a finger and press, with a fixed ("public") and with a random ("random static") address.
3. The link breaks exactly at the key and exactly at the proof: pairing still succeeds.
4. KVM or board loses power after pairing: the next press works.
5. Power fails during pairing: afterwards it is either paired or a new try succeeds. There is no state one cannot get out of.
6. Window closed: the KVM says "hold the button", and the old key stays valid.
7. Two KVMs, two boards and two fingers in reach at the same time: every KVM presses only its own button.
8. Other people's Bluetooth devices and broken packets do not disturb the search.
9. A stranger without a window, without encryption or with the wrong key is refused. A stranger who takes all places and stays, or who comes back again and again, does not prevent a press.
10. Finger in the wrong mode, with a password, connected to its app or not to be heard at all: a message one can understand.
11. Deliberate mistakes: with one built in, the matching check fails.
12. The press tests run with a key that was really paired.
13. The firmware for the real Mini W and the real board builds and fits.
14. The power panel can be used on a simulated phone from the extensions menu to the press, and shows the result of the press. The menu has the power button and nothing the Mini cannot do. The complete real firmware announces the menu.
15. Pair the same board again, and the answer gets lost until the end: the button still presses afterwards.
16. Power fails exactly at the key, at the proof and at the yes of the board, on either side: if the KVM has said "paired", the next press works. Otherwise a second try succeeds.
17. The radio of the board hangs, also right at the end of the 2 minutes or already when it is switched on: the board restarts without help and can be pressed.
18. Bluetooth in the KVM hangs briefly, stays silent, cannot be switched on or finds too little memory: an honest message, and afterwards it works without a restart.
19. The button on the board: 2.5 seconds do not open the window, 3 seconds open it once, and a long hold does not open it several times. The light shows it.
20. A command that never reached the board cannot be sent later by a stranger.
21. The KVM set up its Wi-Fi over Bluetooth before: pairing and pressing still work.
22. A single command to the KVM's radio chip gets lost, each one in turn: the KVM does not crash, reports honestly, and a press works again within two minutes.
23. The same KVM searches, pairs and presses again and again without a restart: it never crashes. This runs with the complete real firmware as well, whose processor has two cores.
24. The KVM loses power during a press: at most one press, "unclear" afterwards, and the next press works. It loses power right after a press: the result is still there.
25. The relay is not opened by the program that closed it: the second timer opens it, the board restarts, and the next press works.
26. A single message from a radio chip gets lost, each one in turn, on either side: nothing hangs for good, and a press works again within two minutes.
27. The finger answers something odd, late or nothing, keeps an old hold time, or the link breaks during the long press: never "pressed" without a press, never a short press that became a long one.
28. A finger was paired in place of a relay board: the board is listed as ready and can be taken back without its button.
29. Every combination of up to three faults, or two in the longest sequences (messages lost, late or twice, links cut, failed saves, power cut) in a press, a pairing or a change of the button: at most one press for a tap, and "pressed" and "not pressed" are true.
30. The power is cut at every single step of writing to flash: the key and the number of the last press are there afterwards, old or new.
31. The KVM leaves its Wi-Fi and comes back in the middle of a press, its radio chip alone loses power (in the middle of a press, and before the KVM had its first address) or does not start with it, and 60 presses follow one another: the KVM stays or comes back, the messages are true, and no memory is lost. Only with the complete real firmware.
32. On the phone, a finger that slides off the button, a second finger or a tap while a press is running sends nothing. An answer that never comes ends in "unclear".
