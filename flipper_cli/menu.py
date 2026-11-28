"""Interactive menu — the ``flipper`` menu, in the style of a Termux control
center: a title banner, numbered options, a ``Choose:`` prompt.

Orange is the Flipper brand colour (ANSI 256-colour 208). Colours are only
emitted when stdout is a TTY and NO_COLOR is unset, so piping still works
and the menu stays readable on a plain terminal.

Running ``flipper`` with no command opens this menu; ``flipper menu`` does
the same. After a command finishes the menu comes back, until you pick
0 (Exit) or hit Ctrl-C / Ctrl-D.
"""

import os
import sys
from types import SimpleNamespace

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
from .errors import FlipperError

# Flipper orange (ANSI 256-colour 208, close to #FF8200).
_ORANGE = "\033[38;5;208m"
_CYAN = "\033[36m"
_GREEN = "\033[32m"
_RED = "\033[31m"
_WHITE = "\033[1;37m"
_DIM = "\033[2m"
_BOLD = "\033[1m"
_RESET = "\033[0m"
_MENU_WIDTH = 46


def _use_color() -> bool:
    """Colours only on a real terminal, and never when NO_COLOR is set."""
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return sys.stdout.isatty()
    except Exception:  # noqa: BLE001 — a closed stdout is not fatal
        return False


def _paint(text: str, color: str = _ORANGE, bold: bool = False) -> str:
    if not _use_color():
        return text
    return f"{color}{_BOLD if bold else ''}{text}{_RESET}"


def _rule(char: str = "━", width: int = _MENU_WIDTH, color: str = _ORANGE) -> str:
    return _paint(char * width, color=color, bold=True)


def _section(name: str) -> str:
    """A centred section header, e.g. ``──── LIVE ────`` in cyan."""
    label = f" {name} "
    dashes = max(2, _MENU_WIDTH - len(label))
    left = dashes // 2
    right = dashes - left
    return _paint("─" * left + label + "─" * right, color=_CYAN, bold=True)


def _banner(transport: str, out, flipper=None) -> None:
    out(_rule())
    # Two-tone title: FLIPPER in orange, CLI in bright white.
    title = _paint("FLIPPER", bold=True) + " " + _paint("CLI", color=_WHITE, bold=True)
    out(f"  {title}  {_paint('v' + __version__, color=_DIM)}")
    out(f"  {_paint('Flipper Zero — Termux Edition', color=_DIM)}")
    out(_rule(char="─", color=_ORANGE))
    # LazyFlipper reports whether a live link is open; a plain Flipper is
    # always connected by the time the menu runs.
    connected = getattr(flipper, "connected", True)
    if connected:
        dot = _paint("●", color=_GREEN, bold=True)
        status = _paint("Connected", color=_GREEN, bold=True)
    else:
        dot = _paint("●", color=_RED, bold=True)
        status = _paint("Not connected", color=_RED, bold=True) + _paint(
            " — plug the Flipper in for live commands", color=_DIM
        )
    out(f"  {dot} {status}")
    out(f"  {_paint('Link:', color=_DIM)} {transport}")
    out("")


def _ask(prompt_fn, text: str, default=None):
    """Prompt once; blank input returns ``default`` (None if unset)."""
    raw = prompt_fn(text)
    raw = raw.strip()
    return default if raw == "" else raw


def _ask_required(prompt_fn, text: str) -> str:
    """Prompt until a non-blank value is given."""
    while True:
        value = _ask(prompt_fn, text)
        if value:
            return value
        prompt_fn("  (required — type a value)\n")


def _ask_int(prompt_fn, text: str, default: int) -> int:
    raw = _ask(prompt_fn, text)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _confirm(prompt_fn, text: str) -> bool:
    return _ask(prompt_fn, text, "n").strip().lower() in ("y", "yes")


# Each entry: (key, label, description, action).
# An action takes (flipper, out, prompt_fn) and returns an exit code.
def _act_connect(flipper, out, _prompt):
    return cmd_connect(flipper, SimpleNamespace(), out)


def _act_info(flipper, out, _prompt):
    return cmd_info(flipper, SimpleNamespace(json=False), out)


def _act_ls(flipper, out, prompt):
    path = _ask(prompt, "  Flipper path [/ext]: ", "/ext")
    tree = _confirm(prompt, "  Recursive? [y/N]: ")
    return cmd_ls(flipper, SimpleNamespace(path=path, tree=tree, json=False), out)


def _act_pull(flipper, out, prompt):
    flipper_path = _ask_required(prompt, "  File on the Flipper: ")
    local = _ask(prompt, "  Save as (blank = same name here): ", None)
    return cmd_pull(flipper, SimpleNamespace(flipper_path=flipper_path, local=local), out)


def _act_push(flipper, out, prompt):
    local = _ask_required(prompt, "  Local file: ")
    flipper_path = _ask_required(prompt, "  Destination on the Flipper: ")
    return cmd_push(flipper, SimpleNamespace(local=local, flipper_path=flipper_path), out)


def _act_backup(flipper, out, prompt):
    dest = _ask(prompt, "  Backup folder (blank = auto-named): ", None)
    full = _confirm(prompt, "  Full .tar backup instead? [y/N]: ")
    return cmd_backup(
        flipper,
        SimpleNamespace(dest=dest, all=False, dirs=None, full=full),
        out,
    )


def _act_nfc_scan(flipper, out, prompt):
    seconds = _ask_int(prompt, "  Scan time in seconds [5]: ", 5)
    return cmd_nfc_scan(flipper, SimpleNamespace(seconds=seconds), out)


def _act_nfc_dump(flipper, out, prompt):
    dest = _ask(prompt, "  Save dump as (blank = auto-named): ", None)
    return cmd_nfc_dump(
        flipper,
        SimpleNamespace(out=dest, protocol=None, key=None, timeout=5000),
        out,
    )


def _act_nfc_emulate(flipper, out, prompt):
    path = _ask_required(prompt, "  .nfc file on the Flipper: ")
    seconds = _ask_int(prompt, "  Emulate for how many seconds [10]: ", 10)
    return cmd_nfc_emulate(flipper, SimpleNamespace(file=path, seconds=seconds), out)


def _act_subghz_capture(flipper, out, prompt):
    freq = _ask_int(prompt, "  Frequency in Hz [433920000]: ", 433920000)
    seconds = _ask_int(prompt, "  Listen for how many seconds [10]: ", 10)
    return cmd_subghz_capture(
        flipper,
        SimpleNamespace(freq=freq, seconds=seconds, raw=False, device=0, out=None),
        out,
    )


def _act_subghz_replay(flipper, out, prompt):
    path = _ask_required(prompt, "  .sub file on the Flipper: ")
    repeat = _ask_int(prompt, "  Replay count [1]: ", 1)
    return cmd_subghz_replay(flipper, SimpleNamespace(file=path, repeat=repeat, device=0), out)


def _act_subghz_tx(flipper, out, prompt):
    key = _ask_required(prompt, "  Hex key to transmit: ")
    freq = _ask_int(prompt, "  Frequency in Hz [433920000]: ", 433920000)
    return cmd_subghz_tx(
        flipper, SimpleNamespace(hex_key=key, freq=freq, count=10, device=0), out
    )


def _act_press(flipper, out, prompt):
    key = _ask_required(prompt, "  Key (up/down/left/right/back/ok): ").lower()
    press_type = _ask(prompt, "  Type — press/release/short/long [short]: ", "short").lower()
    return cmd_press(flipper, SimpleNamespace(key=key, type=press_type), out)


def _act_reboot(flipper, out, prompt):
    if not _confirm(prompt, "  Reboot the Flipper? [y/N]: "):
        out("  Cancelled.")
        return 0
    return cmd_reboot(flipper, SimpleNamespace(), out)


def _act_can_decode(_flipper, out, prompt):
    """Offline: decode a CAN log file. Never touches the Flipper."""
    path = _ask_required(prompt, "  CAN log file: ")
    return cmd_can_decode(SimpleNamespace(file=path, id=None, obd_only=False,
                                         summary=False, json=False), out)


def _act_can_calc(_flipper, out, prompt):
    """Offline: calculate an OBD-II PID value from hex bytes."""
    pid = _ask_required(prompt, "  PID in hex (e.g. 0C = RPM): ")
    hex_bytes = _ask_required(prompt, "  Data bytes in hex (e.g. 1A F8): ").split()
    return cmd_can_calc(SimpleNamespace(pid=pid, hex_bytes=hex_bytes), out)


ENTRIES = [
    ("1", "Connect", "test the link, show device info", _act_connect),
    ("2", "Info", "device + power + storage", _act_info),
    ("3", "List files", "browse the SD card", _act_ls),
    ("4", "Pull file", "download a file from the Flipper", _act_pull),
    ("5", "Push file", "upload a file to the Flipper", _act_push),
    ("6", "Backup", "back up saved cards/remotes", _act_backup),
    ("7", "NFC scan", "scan for an NFC tag", _act_nfc_scan),
    ("8", "NFC dump", "dump a tag to a .nfc file", _act_nfc_dump),
    ("9", "NFC emulate", "emulate a saved .nfc file", _act_nfc_emulate),
    ("10", "Sub-GHz capture", "listen and save what is received", _act_subghz_capture),
    ("11", "Sub-GHz replay", "replay a saved .sub file", _act_subghz_replay),
    ("12", "Sub-GHz transmit", "transmit a raw hex key", _act_subghz_tx),
    ("13", "Press key", "send a button press", _act_press),
    ("14", "Reboot", "reboot the Flipper", _act_reboot),
    ("15", "CAN decode file", "translate a CAN log (offline)", _act_can_decode),
    ("16", "CAN calculate PID", "OBD-II value from hex (offline)", _act_can_calc),
]

_BY_KEY = {entry[0]: entry for entry in ENTRIES}

# Display grouping: (section title, [keys in order]).
SECTIONS = [
    ("LIVE", ["1", "2", "13", "14"]),
    ("FILES", ["3", "4", "5", "6"]),
    ("NFC", ["7", "8", "9"]),
    ("SUB-GHZ", ["10", "11", "12"]),
    ("CAN  ·  OFFLINE", ["15", "16"]),
]


def _show_menu(transport: str, out, flipper=None) -> None:
    _banner(transport, out, flipper)
    for section, keys in SECTIONS:
        out(_section(section))
        for key in keys:
            _k, label, desc, _action = _BY_KEY[key]
            out(
                f"  {_paint(key + ')', bold=True)} "
                f"{_paint(label, color=_WHITE, bold=True):<18} "
                f"{_paint(desc, color=_DIM)}"
            )
        out("")
    out(_rule(char="─", color=_ORANGE))
    out(
        f"  {_paint('0)', bold=True)} "
        f"{_paint('Exit', color=_WHITE, bold=True):<18} "
        f"{_paint('leave the menu', color=_DIM)}"
    )
    out(_rule())
    out(_paint("  Tip: CAN decode + PID calc work with no Flipper attached.", color=_DIM))
    out("")


def run_menu(flipper, transport: str, out=None, prompt_fn=None) -> int:
    """Run the interactive menu loop. Returns an exit code.

    ``flipper`` may be a LazyFlipper: the menu opens without a live link,
    and the first Flipper command connects on demand. Offline commands
    (CAN decode/calc) never connect.
    """
    out = out or print
    prompt_fn = prompt_fn or input
    while True:
        _show_menu(transport, out, flipper)
        try:
            choice = prompt_fn("Choose: ")
        except (EOFError, KeyboardInterrupt):
            out("")
            return 0
        choice = (choice or "").strip().lower()
        if choice in ("0", "q", "quit", "exit"):
            return 0
        entry = _BY_KEY.get(choice)
        if entry is None:
            out(f"  Unknown choice {choice!r} — pick a number from the menu.")
            out("")
            continue
        _key, _label, _desc, action = entry
        out("")
        try:
            code = action(flipper, out, prompt_fn)
        except FlipperError as exc:
            out(f"flipper: {exc}")
            code = 1
        except (EOFError, KeyboardInterrupt):
            out("")
            return 0
        out("")
        if code not in (0, None):
            out(f"  (that command exited with code {code})")
            out("")
