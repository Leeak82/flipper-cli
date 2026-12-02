# Flipper CLI for Termux

Control a Flipper Zero from an Android terminal, or use the offline CAN log decoder and OBD-II calculator on their own. Run `flipper` to open the numbered menu.

<a href="docs/images/termux-menu.webp"><img src="docs/images/termux-menu.webp" width="320" alt="Flipper CLI v0.3.1 in Termux with the device disconnected and offline CAN tools available"></a>

## Install in Termux

Extract the ZIP and open the directory containing `pyproject.toml`. Then run

```sh
pkg install python
python -m pip install .
flipper
```

The package requires Python 3.9 or newer. Live device commands use pyFlipper. For an offline-only installation, use `python -m pip install --no-deps .`. Try `flipper can calc 0C 1A F8` to decode an engine speed of 1726 rpm.

## Connect the Flipper (Termux path)

Stock Android does not expose `/dev/ttyACM*` to Termux, so the CLI talks to
the Flipper through a bridge app that turns USB serial into a websocket:

1. Plug the Flipper into the phone with a **USB-OTG cable**.
2. Install **OTGSerial2WebSocket** (Play Store, by the pyFlipper author) and
   start it. It serves the Flipper's serial port as a websocket on the
   phone, default port **1337**.
3. Run `flipper connect`. You should see the device info.

```sh
$ flipper connect
Connected to Flipper Zero:
  firmware: 1.3.4
  model: Flipper Zero
  ...
```

If it fails you get a plain message, not a traceback:

```sh
$ flipper info
flipper: Could not connect to the Flipper on websocket ws://localhost:1337
(OTGSerial2WebSocket bridge): [Errno 111] Connection refused
Check the Flipper is plugged in via OTG, the bridge app
(OTGSerial2WebSocket) is running, and the address is right.
```

**Caveats about the bridge:** OTGSerial2WebSocket is closed-source and hasn't
been updated since May 2023. An open-source alternative,
[usb-serial-bridge](https://github.com/tmrisdaone/usb-serial-bridge) (MIT),
bridges USB serial into Termux over a Unix socket instead of a websocket —
pyFlipper can't use it directly. One more thing worth testing on the phone:
a guide claims `/dev/ttyACM0` *does* appear in Termux after granting USB
permission via `termux-usb`. If that's true on your phone, skip the bridge
entirely and use `flipper --serial /dev/ttyACM0 …`.

### Other transports

```sh
flipper --serial /dev/ttyACM0 info     # direct serial (desktop / rooted phone)
flipper --tcp 192.168.1.5:22170 info   # TCP bridge
flipper --ws ws://192.168.1.5:1337 info
```

Defaults can be set once with env vars instead of flags:

```sh
export FLIPPER_WS=ws://localhost:1337   # or FLIPPER_SERIAL / FLIPPER_TCP
```

## CAN bus hex translation (offline — no Flipper needed)

This is the part that works **without the Flipper plugged in**. Give it a
CAN log file and it turns each frame's hex into something readable — the
arbitration ID (standard 11-bit or extended 29-bit), the DLC, the data
bytes in hex, decimal and ASCII, and the decoded OBD-II value when the
frame is a diagnostic response.

```sh
$ flipper can decode capture.log
1700000000.100000 ID 7E8 (2024) DLC 5  04 41 0C 1A F8  | 4 65 12 26 248 | .A...  -> Engine RPM: 1726 rpm
1700000000.200000 ID 7E8 (2024) DLC 4  03 41 05 5A  | 3 65 5 90 | .A.Z  -> Engine coolant temperature: 50 °C
ID 123 (291) DLC 4  DE AD BE EF  | 222 173 190 239 | ....
```

Formats understood (one frame per line): **candump** (`(ts) can0 123#DEADBEEF`),
**`ID: 0x2A6 DATA: 3C 80 …`**, space-separated (`7E8 04 41 0C 1A F8`), **CSV**
(`timestamp,id,data` or `id,dlc,data`), and raw hex. Lines that match none
of these are reported, not silently dropped.

Options: `--id 7E8` (only that ID), `--obd-only` (only OBD-II responses),
`--summary` (frame count per ID), `--json` (machine-readable).

Calculate a single PID value from hex bytes — no file needed:

```sh
$ flipper can calc 0C 1A F8
PID 0x0C (Engine RPM): 1726 rpm
$ flipper can calc 0D 2A
PID 0x0D (Vehicle speed): 42 km/h
```

Built-in OBD-II PIDs (SAE J1979 mode 01): engine load, coolant temp, fuel
trims, fuel pressure, manifold pressure, RPM, speed, timing advance,
intake air temp, MAF, throttle, run time, distance with MIL on, fuel level,
distance since codes cleared, barometric pressure, module voltage, absolute
load, equivalence ratio, ambient temp, accelerator pedal, oil temp, fuel
rate, and the supported-PIDs bitfields. A DBC file would give signal names
for a specific car; this decoder needs none — it decodes the frame
structure and the standard PIDs.

The menu has the same two CAN options (15 and 16), and they work offline:
the menu now opens without a Flipper attached and only connects when you
pick a live command.

## The menu

Run `flipper` with no command (or `flipper menu`) and you get an
interactive menu, in the style of a Termux control center — an orange
**FLIPPER CLI** title banner, a coloured connection dot (green when the
Flipper is linked, red when it is not), commands grouped under cyan
section headers, and a `Choose:` prompt.
Type a number and hit enter; the menu comes back after each command until
you pick `0` to exit. Commands that need arguments (pull, push, NFC dump,
…) ask for them one at a time, with the default shown in brackets.

The title and option numbers are Flipper orange on a real terminal. Set
`NO_COLOR=1` or pipe the output to turn colours off. The menu opens even
without a Flipper attached — it connects lazily on the first live command,
and the two CAN options work offline. Every command is still available
directly too (`flipper backup`, `flipper nfc scan`, …) for scripts — the
menu is just the friendly front door.

## Commands

```
flipper                               interactive menu (default)
flipper menu                          interactive menu
flipper connect                       test the link, print device info
flipper info [--json]                 device + power + /ext storage info
flipper ls [path] [--tree] [--json]   list files (default /ext)
flipper pull <flipper-path> [local]   download a text file
flipper push <local> <flipper-path>   upload a text file
flipper backup [dest] [--all] [--dirs D,...] [--full]
                                      back up saved cards/remotes
flipper nfc scan [--seconds N]        scan for an NFC tag
flipper nfc dump [--out FILE] [--protocol P] [--key KEY]
                                      dump the tag, pull the .nfc to the phone
flipper nfc emulate <file> [--seconds N]
flipper subghz capture [--freq HZ] [--seconds N] [--raw] [--out FILE]
flipper subghz replay <file> [--repeat N] [--device 0|1]
flipper subghz tx <hex> [--freq HZ] [--count N] [--device 0|1]
flipper press <key> [--type press|release|short|long]
                                      up/down/left/right/back/ok
flipper reboot
flipper can decode <file> [--id ID] [--obd-only] [--summary] [--json]
                                      translate a CAN log (offline)
flipper can calc <pid> <hex...>       OBD-II value from hex (offline)
```

Exit codes: `0` ok, `1` Flipper/connection failure, `2` usage error.

## Example session

```sh
# 1. Prove the link
flipper connect

# 2. Back up everything saved on the Flipper
flipper backup
# -> flipper-backup-20261128-130500/nfc/card1.nfc
# -> flipper-backup-20261128-130500/subghz/remote.sub
# -> Backup done: 6 file(s) in flipper-backup-20261128-130500

# 3. Push a new IR remote to the Flipper
flipper push tv-remote.ir /ext/infrared/tv-remote.ir

# 4. Dump a tag: hold it to the Flipper, save the .nfc locally
flipper nfc dump --out mycard.nfc
# -> NFC dump saved to mycard.nfc

# 5. Listen for a Sub-GHz remote for 30 seconds
flipper subghz capture --seconds 30 --out capture.txt

# 6. Replay a saved remote
flipper subghz replay /ext/subghz/remote.sub
```

## What backup covers

`flipper backup` copies the five saved-data directories — `/ext/nfc`,
`/ext/subghz`, `/ext/rfid`, `/ext/infrared`, `/ext/ibutton` — mirroring them
into a timestamped local directory. `--all` backs up the whole `/ext` text
tree instead; `--dirs nfc,subghz` picks specific dirs. `--full` writes a
device-side `.tar` with `update backup` and tells you to fetch it by USB
mass storage or qFlipper (see the limit below).

## Honest limits

- **Text files only.** pyFlipper's `storage.read` / `storage.write.file`
  transfer text. That covers everything saved cards/remotes are made of
  (.nfc / .sub / .rfid / .ir / .ibtn). Binary files (.fap, .bin, .png, .wav,
  .tar) are **refused** rather than silently corrupted — move those with USB
  mass storage or qFlipper.
- **Push is slow.** `storage.write.file` streams at ~900 B/s, so a 10 KB .ir
  file takes ~11 s. The CLI warns you up front for larger files.
- **Mifare Classic dump needs keys.** The firmware `dump` reads Mifare
  Classic keys from the per-UID cache (`/ext/nfc/.cache/<UID>.keys`), which
  the GUI writes after a successful read. Without it the dump fails with
  "failed to read" and the CLI reports that honestly. `flipper.nfc`
  in pyFlipper can rebuild the cache from an existing `.nfc` dump — that
  helper is not wired into the CLI yet.
- **No screen capture.** pyFlipper has no screen/screenshot/protobuf API, so
  there is no `flipper screen` command. Screen streaming would need a
  separate protobuf RPC client (see
  [lomalkin/flipperzero-cli-tools](https://github.com/lomalkin/flipperzero-cli-tools)
  for how that works). Key control *is* available — `flipper press ok`.
- **Sub-GHz capture output is raw.** pyFlipper returns the firmware's decoded
  text without parsing it into structured records. The CLI saves that text
  verbatim and reports any new `.sub` files that appeared during the capture.

## Testing status

The suite contains 36 tests. From a checkout with the package and its dependencies installed, run

```sh
python -m unittest discover -s tests
```

The suite covers the menu, command parsing, offline CAN decoding and device commands using a simulated Flipper. Two connection-error tests require pyFlipper and exercise a closed WebSocket port and a missing serial device. Live Android USB bridging, transfers and radio operations require separate testing on hardware.

## Support

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/anthonyleebuilds)

## License

MIT. pyFlipper is MIT (wh00hw). This wrapper is MIT too.
