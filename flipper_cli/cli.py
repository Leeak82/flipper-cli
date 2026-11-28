"""flipper — command-line control for the Flipper Zero, built for Termux.

Usage:
    flipper [--ws URL | --serial DEV | --tcp HOST:PORT] <command> [args]

Transport (first flag wins, then env, then default):
    --ws URL        websocket bridge, e.g. ws://localhost:1337 (default)
    --serial DEV    serial port, e.g. /dev/ttyACM0
    --tcp HOST:PORT TCP bridge, e.g. 192.168.1.5:22170
    Env: FLIPPER_WS / FLIPPER_SERIAL / FLIPPER_TCP

Commands:
    connect                 test the link, print device info
    info [--json]           device + power + /ext storage info
    ls [path] [--tree] [--json]
                            list files on the SD card (default /ext)
    pull <flipper-path> [local]
                            download a text file from the Flipper
    push <local> <flipper-path>
                            upload a text file to the Flipper
    backup [dest] [--all] [--dirs D,...] [--full]
                            back up saved cards/remotes
    nfc scan [--seconds N]  scan for an NFC tag
    nfc dump [--out FILE] [--protocol P] [--key KEY] [--timeout MS]
                            dump the tag to a .nfc file, pull it to the phone
    nfc emulate <file> [--seconds N]
                            emulate a saved .nfc file
    subghz capture [--freq HZ] [--seconds N] [--raw] [--out FILE]
                            listen and save what is received
    subghz replay <file> [--repeat N] [--device 0|1]
                            replay a saved .sub file
    subghz tx <hex> [--freq HZ] [--count N] [--device 0|1]
                            transmit a raw hex key
    press <key> [--type press|release|short|long]
                            send a button press (up/down/left/right/back/ok)
    reboot                  reboot the Flipper

Exit codes: 0 ok, 1 Flipper/connection failure, 2 usage error.
"""

import argparse
import sys

from . import __version__
from .can import cmd_can_calc, cmd_can_decode
from .commands import (
    cmd_backup,
    cmd_connect,
    cmd_info,
    cmd_ls,
    cmd_nfc_dump,
    cmd_nfc_emulate,
    cmd_nfc_scan,
    cmd_press,
    cmd_pull,
    cmd_push,
    cmd_reboot,
    cmd_subghz_capture,
    cmd_subghz_replay,
    cmd_subghz_tx,
)
from .connection import LazyFlipper, close, connect, describe_transport, resolve_transport
from .errors import FlipperError
from .menu import run_menu


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flipper",
        description="Command-line control for the Flipper Zero (Termux-first).",
    )
    parser.add_argument("--version", action="version", version=f"flipper-cli {__version__}")
    parser.add_argument("--ws", metavar="URL", default=None,
                        help="websocket bridge URL (default: $FLIPPER_WS or ws://localhost:1337)")
    parser.add_argument("--serial", metavar="DEV", default=None,
                        help="serial device, e.g. /dev/ttyACM0 (default: $FLIPPER_SERIAL)")
    parser.add_argument("--tcp", metavar="HOST:PORT", default=None,
                        help="TCP bridge address (default: $FLIPPER_TCP)")

    sub = parser.add_subparsers(dest="command", metavar="command")

    sub.add_parser("connect", help="test the link and print device info")

    p = sub.add_parser("info", help="device + power + /ext storage info")
    p.add_argument("--json", action="store_true", help="print as JSON")

    p = sub.add_parser("ls", help="list files on the SD card")
    p.add_argument("path", nargs="?", default="/ext", help="Flipper path (default /ext)")
    p.add_argument("--tree", action="store_true", help="recursive listing")
    p.add_argument("--json", action="store_true", help="print as JSON")

    p = sub.add_parser("pull", help="download a text file from the Flipper")
    p.add_argument("flipper_path", help="path on the Flipper, e.g. /ext/nfc/card.nfc")
    p.add_argument("local", nargs="?", default=None, help="local destination (default: ./<name>)")

    p = sub.add_parser("push", help="upload a text file to the Flipper")
    p.add_argument("local", help="local file to upload")
    p.add_argument("flipper_path", help="destination on the Flipper, e.g. /ext/nfc/card.nfc")

    p = sub.add_parser("backup", help="back up saved cards/remotes")
    p.add_argument("dest", nargs="?", default=None,
                   help="local directory (default: ./flipper-backup-<timestamp>)")
    p.add_argument("--all", action="store_true", help="back up the whole /ext text tree")
    p.add_argument("--dirs", metavar="D,...", default=None,
                   help="comma-separated Flipper dirs to back up (default: nfc,subghz,rfid,infrared,ibutton)")
    p.add_argument("--full", action="store_true",
                   help="device-side .tar backup instead (fetch it via mass storage / qFlipper)")

    p = sub.add_parser("nfc", help="NFC commands")
    nfc_sub = p.add_subparsers(dest="nfc_command", metavar="nfc-command", required=True)
    p_scan = nfc_sub.add_parser("scan", help="scan for an NFC tag")
    p_scan.add_argument("--seconds", type=int, default=5, help="scan time (default 5)")
    p_dump = nfc_sub.add_parser("dump", help="dump the tag to a .nfc file and pull it")
    p_dump.add_argument("--out", default=None, help="local file (default: ./nfc-dump-<timestamp>.nfc)")
    p_dump.add_argument("--protocol", default=None,
                        help="firmware protocol token, e.g. mfc, mfu, 14_4a")
    p_dump.add_argument("--key", default=None, help="single key for Ultralight (hex)")
    p_dump.add_argument("--timeout", type=int, default=5000, help="dump timeout in ms (default 5000)")
    p_emu = nfc_sub.add_parser("emulate", help="emulate a saved .nfc file")
    p_emu.add_argument("file", help="path on the Flipper, e.g. /ext/nfc/card.nfc")
    p_emu.add_argument("--seconds", type=int, default=10, help="emulation time (default 10)")

    p = sub.add_parser("subghz", help="Sub-GHz commands")
    sg_sub = p.add_subparsers(dest="subghz_command", metavar="subghz-command", required=True)
    p_cap = sg_sub.add_parser("capture", help="listen and save what is received")
    p_cap.add_argument("--freq", type=int, default=433920000, help="frequency in Hz (default 433920000)")
    p_cap.add_argument("--seconds", type=int, default=10, help="listen time (default 10)")
    p_cap.add_argument("--raw", action="store_true", help="raw capture mode")
    p_cap.add_argument("--device", type=int, default=0, choices=[0, 1],
                       help="0 = internal CC1101, 1 = external (default 0)")
    p_cap.add_argument("--out", default=None, help="local file (default: ./subghz-capture-<timestamp>.txt)")
    p_rep = sg_sub.add_parser("replay", help="replay a saved .sub file")
    p_rep.add_argument("file", help="path on the Flipper, e.g. /ext/subghz/remote.sub")
    p_rep.add_argument("--repeat", type=int, default=1, help="replay count (default 1)")
    p_rep.add_argument("--device", type=int, default=0, choices=[0, 1], help="0 = internal, 1 = external (default 0)")
    p_tx = sg_sub.add_parser("tx", help="transmit a raw hex key")
    p_tx.add_argument("hex_key", help="hex key to transmit, e.g. DEADBEEF")
    p_tx.add_argument("--freq", type=int, default=433920000, help="frequency in Hz (default 433920000)")
    p_tx.add_argument("--count", type=int, default=10, help="transmit count (default 10)")
    p_tx.add_argument("--device", type=int, default=0, choices=[0, 1], help="0 = internal, 1 = external (default 0)")

    p = sub.add_parser("press", help="send a button press to the Flipper")
    p.add_argument("key", choices=["up", "down", "left", "right", "back", "ok"])
    p.add_argument("--type", dest="type", default="short",
                   choices=["press", "release", "short", "long"], help="press type (default short)")

    sub.add_parser("reboot", help="reboot the Flipper")

    sub.add_parser("menu", help="interactive menu (also the default with no command)")

    p = sub.add_parser("can", help="CAN bus hex translation (offline, no Flipper needed)")
    can_sub = p.add_subparsers(dest="can_command", metavar="can-command", required=True)
    p_dec = can_sub.add_parser("decode", help="decode a CAN log file into readable frames")
    p_dec.add_argument("file", help="CAN log file (candump, CSV, 'ID: 0x.. DATA: ..', raw hex)")
    p_dec.add_argument("--id", metavar="ID", default=None,
                       help="only show frames with this CAN ID (hex, e.g. 7E8)")
    p_dec.add_argument("--obd-only", action="store_true",
                       help="only show OBD-II responses")
    p_dec.add_argument("--summary", action="store_true",
                       help="count frames per ID instead of listing them")
    p_dec.add_argument("--json", action="store_true", help="print as JSON")
    p_calc = can_sub.add_parser("calc", help="calculate an OBD-II PID value from hex bytes")
    p_calc.add_argument("pid", help="PID in hex, e.g. 0C for engine RPM")
    p_calc.add_argument("hex_bytes", nargs="+", help="data bytes in hex, e.g. 1A F8")
    return parser


# command name -> (handler, needs_connection)
_COMMANDS = {
    "connect": (cmd_connect, True),
    "info": (cmd_info, True),
    "ls": (cmd_ls, True),
    "pull": (cmd_pull, True),
    "push": (cmd_push, True),
    "backup": (cmd_backup, True),
    "reboot": (cmd_reboot, True),
    "press": (cmd_press, True),
}

_NFC_COMMANDS = {
    "scan": cmd_nfc_scan,
    "dump": cmd_nfc_dump,
    "emulate": cmd_nfc_emulate,
}

_SUBGHZ_COMMANDS = {
    "capture": cmd_subghz_capture,
    "replay": cmd_subghz_replay,
    "tx": cmd_subghz_tx,
}


def _dispatch(args, flipper, out, transport_desc: str = "") -> int:
    if args.command == "menu":
        return run_menu(flipper, transport_desc, out=out)
    if args.command == "can":
        if args.can_command == "decode":
            return cmd_can_decode(args, out)
        if args.can_command == "calc":
            return cmd_can_calc(args, out)
        raise FlipperError("can needs a subcommand: decode | calc")
    if args.command in _COMMANDS:
        handler, _needs = _COMMANDS[args.command]
        return handler(flipper, args, out)
    if args.command == "nfc":
        handler = _NFC_COMMANDS.get(args.nfc_command)
        if handler is None:
            raise FlipperError("nfc needs a subcommand: scan | dump | emulate")
        return handler(flipper, args, out)
    if args.command == "subghz":
        handler = _SUBGHZ_COMMANDS.get(args.subghz_command)
        if handler is None:
            raise FlipperError("subghz needs a subcommand: capture | replay | tx")
        return handler(flipper, args, out)
    raise FlipperError(f"unknown command: {args.command!r}")


def main(argv=None, out=None) -> int:
    """CLI entry point. Returns an exit code (does not call sys.exit)."""
    out = out or print
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        # Bare `flipper` opens the interactive menu, like typing `m`.
        args.command = "menu"
    # --dirs is a comma-separated string; normalise it to a list of paths.
    if getattr(args, "dirs", None):
        args.dirs = [d.strip() for d in args.dirs.split(",") if d.strip()]
    # `can` is offline — it reads files and computes values, no Flipper needed.
    if args.command == "can":
        return _dispatch(args, None, out)
    try:
        kind, value = resolve_transport(args)
        transport_desc = describe_transport(kind, value)
    except FlipperError as exc:
        print(f"flipper: {exc}", file=sys.stderr)
        return 1
    if args.command == "menu":
        # The menu opens without a Flipper attached; it connects lazily on
        # the first command that needs the device (offline CAN commands
        # never connect at all).
        flipper = LazyFlipper(lambda: connect(kind, value))
        try:
            return _dispatch(args, flipper, out, transport_desc)
        except FlipperError as exc:
            print(f"flipper: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nflipper: interrupted", file=sys.stderr)
            return 130
        finally:
            close(flipper)
    try:
        flipper = connect(kind, value)
    except FlipperError as exc:
        print(f"flipper: {exc}", file=sys.stderr)
        return 1
    try:
        return _dispatch(args, flipper, out, transport_desc)
    except FlipperError as exc:
        print(f"flipper: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nflipper: interrupted", file=sys.stderr)
        return 130
    finally:
        close(flipper)


def entry_point() -> None:
    sys.exit(main())


if __name__ == "__main__":
    entry_point()
