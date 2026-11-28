"""CAN bus hex translation and calculation — offline, no Flipper needed.

Reads a CAN capture file and turns each frame's hex into something readable:
the arbitration ID (standard 11-bit or extended 29-bit), the DLC, the data
bytes (hex, decimal, printable ASCII), and — for OBD-II responses — the
decoded engineering value using the standard SAE J1979 formulas.

Also a calculator: give it a PID and the hex data bytes and it applies the
formula, e.g. RPM = ((A*256)+B)/4.

Formats understood (one frame per line):
- candump (can-utils): ``(1234567890.123456) can0 123#DEADBEEF``,
  ``can0 123#DEADBEEF``, or plain ``123#DEADBEEF``. Extended IDs use 8 hex
  digits (``12345678#...``). ``#R`` marks a remote frame.
- ``ID: 0x2A6 DATA: 3C 80 00 17 04 00 00 00`` (SavvyCAN / logger style).
- Space-separated: ``7E8 04 41 0C 1A F8`` (first token = ID, rest = data).
- CSV: ``timestamp,id,data`` or ``id,dlc,data`` or ``id,data`` (header row
  skipped when the first field is not hex).
- Raw hex: a run of hex bytes with no ID is treated as a data-only frame
  (ID shown as ``?``) — pass ``--id`` to assign one.

A DBC file would give signal names, scaling and units for a specific car;
this decoder does not need one — it decodes the frame structure and the
standard OBD-II PIDs, which cover the common diagnostic values.
"""

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- frame model
@dataclass
class CanFrame:
    """One decoded CAN frame."""
    can_id: int | None            # None = data-only line (no ID parsed)
    extended: bool                # True = 29-bit ID, False = 11-bit ID
    data: bytes                   # 0-8 bytes (Classical CAN)
    timestamp: float | None = None
    interface: str | None = None
    rtr: bool = False             # remote transmission request
    line_no: int = 0
    raw: str = ""                 # original line, for error reporting

    @property
    def dlc(self) -> int:
        return len(self.data)

    @property
    def id_hex(self) -> str:
        if self.can_id is None:
            return "?"
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"

    @property
    def data_hex(self) -> str:
        return " ".join(f"{b:02X}" for b in self.data)

    @property
    def data_dec(self) -> str:
        return " ".join(str(b) for b in self.data)

    @property
    def data_ascii(self) -> str:
        return "".join(chr(b) if 32 <= b < 127 else "." for b in self.data)


# ---------------------------------------------------------------- OBD-II PIDs
# Mode 01 (current data), SAE J1979. Each entry: (name, unit, n_bytes,
# formula). The formula takes the data bytes (after the mode+PID bytes)
# and returns a number or a string.
def _u8(b): return b[0]
def _u16(b): return (b[0] << 8) | b[1]


def _clean(value):
    """Drop a trailing .0 so 1726.0 prints as 1726."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value

OBD_PIDS = {
    0x00: ("Supported PIDs 01-20", "", 4, lambda b: "bitfield " + " ".join(f"{x:02X}" for x in b[:4])),
    0x04: ("Calculated engine load", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x05: ("Engine coolant temperature", "°C", 1, lambda b: _u8(b) - 40),
    0x06: ("Short term fuel trim — Bank 1", "%", 1, lambda b: round((_u8(b) - 128) * 100 / 128, 1)),
    0x07: ("Short term fuel trim — Bank 2", "%", 1, lambda b: round((_u8(b) - 128) * 100 / 128, 1)),
    0x08: ("Long term fuel trim — Bank 1", "%", 1, lambda b: round((_u8(b) - 128) * 100 / 128, 1)),
    0x09: ("Long term fuel trim — Bank 2", "%", 1, lambda b: round((_u8(b) - 128) * 100 / 128, 1)),
    0x0A: ("Fuel pressure", "kPa", 1, lambda b: _u8(b) * 3),
    0x0B: ("Intake manifold absolute pressure", "kPa", 1, lambda b: _u8(b)),
    0x0C: ("Engine RPM", "rpm", 2, lambda b: round(_u16(b) / 4, 1)),
    0x0D: ("Vehicle speed", "km/h", 1, lambda b: _u8(b)),
    0x0E: ("Timing advance", "°", 1, lambda b: round(_u8(b) / 2 - 64, 1)),
    0x0F: ("Intake air temperature", "°C", 1, lambda b: _u8(b) - 40),
    0x10: ("MAF air flow rate", "g/s", 2, lambda b: round(_u16(b) / 100, 2)),
    0x11: ("Throttle position", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x1F: ("Run time since engine start", "s", 2, lambda b: _u16(b)),
    0x20: ("Supported PIDs 21-40", "", 4, lambda b: "bitfield " + " ".join(f"{x:02X}" for x in b[:4])),
    0x21: ("Distance traveled with MIL on", "km", 2, lambda b: _u16(b)),
    0x2F: ("Fuel tank level input", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x31: ("Distance traveled since DTCs cleared", "km", 2, lambda b: _u16(b)),
    0x33: ("Barometric pressure", "kPa", 1, lambda b: _u8(b)),
    0x40: ("Supported PIDs 41-60", "", 4, lambda b: "bitfield " + " ".join(f"{x:02X}" for x in b[:4])),
    0x42: ("Control module voltage", "V", 2, lambda b: round(_u16(b) / 1000, 2)),
    0x43: ("Absolute load value", "%", 2, lambda b: round(_u16(b) * 100 / 255, 1)),
    0x45: ("Commanded equivalence ratio", "λ", 2, lambda b: round(_u16(b) / 32768, 3)),
    0x46: ("Ambient air temperature", "°C", 1, lambda b: _u8(b) - 40),
    0x49: ("Accelerator pedal position D", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x4A: ("Accelerator pedal position E", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x4B: ("Accelerator pedal position F", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x4C: ("Commanded throttle actuator", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x5A: ("Relative accelerator pedal position", "%", 1, lambda b: round(_u8(b) * 100 / 255, 1)),
    0x5C: ("Engine oil temperature", "°C", 1, lambda b: _u8(b) - 40),
    0x5E: ("Engine fuel rate", "L/h", 2, lambda b: round(_u16(b) / 20, 1)),
}

# OBD-II response IDs (ECU replies to a scan tool). 0x7E8-0x7EF are the
# physical replies (request ID + 8); 0x7DF is the functional broadcast
# request. 29-bit: 0x18DB33F1 broadcast, 0x18DAF1xx replies.
OBD_RESPONSE_IDS = set(range(0x7E8, 0x7F0))
OBD_REQUEST_ID = 0x7DF


def decode_obd(frame: CanFrame):
    """Decode an OBD-II response frame.

    Returns ``(pid, name, value, unit)`` or None when the frame is not a
    recognisable OBD-II Service 01 response. The frame data layout is:
    [length, 0x41 (mode 01 response), PID, data bytes...].
    """
    if frame.can_id is None or frame.rtr or len(frame.data) < 3:
        return None
    if frame.can_id not in OBD_RESPONSE_IDS and frame.can_id != OBD_REQUEST_ID:
        return None
    if frame.data[1] != 0x41:  # mode 01 response
        return None
    pid = frame.data[2]
    entry = OBD_PIDS.get(pid)
    if entry is None:
        return (pid, f"PID 0x{pid:02X} (unknown)", None, "")
    name, unit, n_bytes, formula = entry
    payload = frame.data[3:3 + n_bytes]
    if len(payload) < n_bytes:
        return (pid, name, None, unit)
    try:
        return (pid, name, _clean(formula(payload)), unit)
    except (IndexError, ZeroDivisionError):
        return (pid, name, None, unit)


def calc_pid(pid: int, data: bytes):
    """Apply an OBD-II PID formula to raw data bytes.

    Returns ``(name, value, unit)``; raises ValueError for an unknown PID
    or too few bytes.
    """
    entry = OBD_PIDS.get(pid)
    if entry is None:
        raise ValueError(f"PID 0x{pid:02X} is not in the built-in table")
    name, unit, n_bytes, formula = entry
    if len(data) < n_bytes:
        raise ValueError(f"PID 0x{pid:02X} needs {n_bytes} data byte(s), got {len(data)}")
    return name, _clean(formula(data[:n_bytes])), unit


# ---------------------------------------------------------------- frame parsing
_CANDUMP_RE = re.compile(
    r"^(?:\((?P<ts>\d+\.\d+)\)\s+)?"          # optional (timestamp)
    r"(?:(?P<iface>\S+)\s+)?"                  # optional interface (can0)
    r"(?P<id>[0-9A-Fa-f]{3,8})"                # ID (3 or 8 hex digits)
    r"#(?P<body>[0-9A-Fa-f]*)"                 # # + data hex (may be empty)
    r"(?:\s|$)"
)
_ID_DATA_RE = re.compile(
    r"^ID:\s*0x(?P<id>[0-9A-Fa-f]+)\s+DATA:\s*(?P<body>[0-9A-Fa-f ]+)\s*$",
    re.IGNORECASE,
)
_HEX_RE = re.compile(r"^[0-9A-Fa-f]+$")
_HEX_BYTE_RE = re.compile(r"^[0-9A-Fa-f]{2}$")


def _hex_to_bytes(text: str) -> bytes | None:
    text = text.replace(" ", "").strip()
    if not text or len(text) % 2 or not _HEX_RE.match(text):
        return None
    try:
        return bytes.fromhex(text)
    except ValueError:
        return None


def _parse_candump(line: str, line_no: int):
    m = _CANDUMP_RE.match(line)
    if not m:
        return None
    id_hex = m.group("id")
    body = m.group("body") or ""
    if body.upper().startswith("R"):
        return CanFrame(int(id_hex, 16), len(id_hex) == 8, b"",
                        timestamp=float(m.group("ts")) if m.group("ts") else None,
                        interface=m.group("iface"), rtr=True, line_no=line_no, raw=line)
    data = _hex_to_bytes(body)
    if data is None:
        return None
    return CanFrame(int(id_hex, 16), len(id_hex) == 8, data,
                    timestamp=float(m.group("ts")) if m.group("ts") else None,
                    interface=m.group("iface"), line_no=line_no, raw=line)


def _parse_id_data(line: str, line_no: int):
    m = _ID_DATA_RE.match(line)
    if not m:
        return None
    data = _hex_to_bytes(m.group("body"))
    if data is None:
        return None
    can_id = int(m.group("id"), 16)
    return CanFrame(can_id, can_id > 0x7FF, data, line_no=line_no, raw=line)


def _parse_csv(line: str, line_no: int):
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 2:
        return None
    # Header row: first field is not hex/number.
    if not _HEX_RE.match(parts[0].replace("0x", "")) and not parts[0].replace(".", "").isdigit():
        return None
    # Find the ID (first hex-looking field) and the data (last hex field).
    fields = parts
    if len(fields) >= 3 and _HEX_RE.match(fields[0].replace(".", "")):
        # timestamp, id, data  (or timestamp, id, dlc, data)
        fields = fields[1:]
    if len(fields) >= 3:
        fields = fields[-2:]  # id, data (drop dlc if present)
    if len(fields) != 2:
        return None
    id_text, data_text = fields
    try:
        can_id = int(id_text, 16)
    except ValueError:
        return None
    data = _hex_to_bytes(data_text)
    if data is None:
        return None
    return CanFrame(can_id, can_id > 0x7FF, data, line_no=line_no, raw=line)


def _parse_space_separated(line: str, line_no: int):
    tokens = line.split()
    if len(tokens) < 2 or not all(_HEX_BYTE_RE.match(t) or _HEX_RE.match(t) for t in tokens):
        return None
    # First token = ID (1-4 hex bytes), rest = data bytes.
    id_token = tokens[0]
    if len(id_token) > 8:
        return None
    try:
        can_id = int(id_token, 16)
    except ValueError:
        return None
    data = _hex_to_bytes("".join(tokens[1:]))
    if data is None or not data:
        return None
    return CanFrame(can_id, can_id > 0x7FF, data, line_no=line_no, raw=line)


def _parse_raw_hex(line: str, line_no: int):
    data = _hex_to_bytes(line)
    if data is None or not data:
        return None
    return CanFrame(None, False, data, line_no=line_no, raw=line)


def parse_line(line: str, line_no: int = 0) -> CanFrame | None:
    """Parse one line of a CAN log. Returns None for blank/comment lines."""
    line = line.strip()
    if not line or line.startswith("#") or line.startswith("//"):
        return None
    for parser in (_parse_candump, _parse_id_data, _parse_csv,
                   _parse_space_separated, _parse_raw_hex):
        frame = parser(line, line_no)
        if frame is not None:
            return frame
    return None


def parse_file(text: str):
    """Parse a whole log. Returns (frames, skipped_lines).

    ``skipped_lines`` is a list of (line_no, line) that matched no format.
    """
    frames, skipped = [], []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith(("#", "//")):
            continue
        frame = parse_line(line, i)
        if frame is None:
            skipped.append((i, line))
        else:
            frames.append(frame)
    return frames, skipped


def parse_hex_arg(text: str) -> bytes:
    """Parse a hex argument (``1AF8``, ``1A F8``, ``0x1AF8``) to bytes."""
    text = text.replace("0x", "").replace(" ", "").strip()
    if not text or len(text) % 2 or not _HEX_RE.match(text):
        raise ValueError(f"not valid hex: {text!r}")
    return bytes.fromhex(text)


def format_frame(frame: CanFrame, obd: bool = True) -> str:
    """One human-readable line for a frame, with OBD-II decoding when it fits."""
    ts = f"{frame.timestamp:12.6f} " if frame.timestamp is not None else ""
    rtr = " RTR" if frame.rtr else ""
    line = (f"{ts}ID {frame.id_hex} ({frame.can_id}){' EXT' if frame.extended else ''} "
            f"DLC {frame.dlc}{rtr}  {frame.data_hex}  | {frame.data_dec} | {frame.data_ascii}")
    if obd:
        decoded = decode_obd(frame)
        if decoded is not None:
            _pid, name, value, unit = decoded
            if value is None:
                line += f"  -> {name}: (not enough data)"
            else:
                line += f"  -> {name}: {value} {unit}".rstrip()
    return line


# ---------------------------------------------------------------- CLI commands
# These are offline: they read files / compute values, never touch a Flipper.
def cmd_can_decode(args, out) -> int:
    """Decode a CAN log file into readable frames."""
    import os
    path = args.file
    if not os.path.isfile(path):
        out(f"flipper: file not found: {path}")
        return 1
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    frames, skipped = parse_file(text)
    if getattr(args, "id", None) is not None:
        want = int(args.id, 16) if isinstance(args.id, str) else args.id
        frames = [f for f in frames if f.can_id == want]
    if getattr(args, "obd_only", False):
        frames = [f for f in frames if decode_obd(f) is not None]
    if getattr(args, "summary", False):
        from collections import Counter
        counts = Counter(f.id_hex for f in frames)
        out(f"{len(frames)} frame(s), {len(counts)} unique ID(s):")
        for id_hex, count in counts.most_common():
            out(f"  {id_hex}: {count}")
        return 0
    if getattr(args, "json", False):
        import json
        out(json.dumps([
            {"id": f.id_hex, "id_dec": f.can_id, "extended": f.extended,
             "dlc": f.dlc, "data_hex": f.data_hex, "data_dec": [b for b in f.data],
             "timestamp": f.timestamp, "rtr": f.rtr}
            for f in frames
        ], indent=2))
        return 0
    for frame in frames:
        out(format_frame(frame))
    if skipped:
        out(f"({len(skipped)} line(s) did not match any known CAN format)")
    if not frames:
        out("(no frames decoded — is this a CAN log? Try candump, CSV, or 'ID: 0x.. DATA: ..' lines.)")
        return 1
    return 0


def cmd_can_calc(args, out) -> int:
    """Calculate an OBD-II PID value from hex data bytes."""
    try:
        pid = int(str(args.pid), 16)
    except ValueError:
        out(f"flipper: PID must be hex, e.g. 0C — got {args.pid!r}")
        return 2
    try:
        data = parse_hex_arg(" ".join(args.hex_bytes))
    except ValueError as exc:
        out(f"flipper: {exc}")
        return 2
    try:
        name, value, unit = calc_pid(pid, data)
    except ValueError as exc:
        out(f"flipper: {exc}")
        return 1
    out(f"PID 0x{pid:02X} ({name}): {value} {unit}".rstrip())
    return 0
