"""Command implementations.

Every command takes a live (or fake, in tests) PyFlipper instance, the parsed
arguments, and an ``out`` callable for user-visible lines. Commands return an
exit code (0 = ok) and raise :class:`FlipperError` on failure. Nothing here
fakes output: if the Flipper is not reachable the caller never gets here
(see :mod:`flipper_cli.connection`), and if a device call fails the error is
surfaced, not papered over.

Honest limits, baked in:
- pyFlipper's ``storage.read`` / ``storage.write.file`` are TEXT-ONLY. The
  Flipper's saved cards/remotes (.nfc / .sub / .rfid / .ir / .ibtn) are all
  text formats, so backup/push/pull work for exactly those. Binary files
  (.fap, .bin, .png, .wav, .tar) are refused with a clear message instead of
  being silently mangled — move those with USB mass storage or qFlipper.
- ``storage.write.file`` streams at ~900 B/s, so pushing a large .ir file
  takes a while; the CLI says so up front.
"""

import json
import os

from .errors import FlipperError
from .paths import (
    BACKUP_DIRS,
    TEXT_EXTENSIONS,
    backup_dir_name,
    dump_file_name,
    is_text_file,
    local_dest,
    looks_like_error,
    normalize_flipper_path,
    safe_join,
    timestamp,
)

# Extensions that are definitely binary on a Flipper. Refused by pull/push
# rather than corrupted by the text-only transfer path.
BINARY_EXTENSIONS = {".fap", ".bin", ".png", ".wav", ".tar", ".elf", ".fuf", ".dat"}


def _print_kv(out, mapping: dict) -> None:
    for key, value in mapping.items():
        out(f"  {key}: {value}")


def _fail_if_error_text(text: str, what: str) -> None:
    if looks_like_error(text or ""):
        raise FlipperError(f"{what} failed: {text.strip()}")


def cmd_connect(flipper, _args, out) -> int:
    """Verify the link and print device info."""
    info = flipper.info.device_info()
    out("Connected to Flipper Zero:")
    _print_kv(out, info)
    return 0


def cmd_info(flipper, args, out) -> int:
    """Device info + power info + /ext storage info."""
    device = flipper.info.device_info()
    power = flipper.info.power_info()
    storage = flipper.storage.info("/ext")
    if getattr(args, "json", False):
        out(json.dumps({"device": device, "power": power, "storage_ext": storage}, indent=2, default=str))
        return 0
    out("Device:")
    _print_kv(out, device)
    out("Power:")
    _print_kv(out, power)
    out("Storage (/ext):")
    _print_kv(out, storage)
    return 0


def cmd_ls(flipper, args, out) -> int:
    """List a directory on the SD card (default /ext)."""
    path = normalize_flipper_path(args.path or "/ext")
    listing = flipper.storage.tree(path) if getattr(args, "tree", False) else flipper.storage.list(path)
    if getattr(args, "json", False):
        out(json.dumps({"path": path, **listing}, indent=2, default=str))
        return 0
    out(f"{path}:")
    for d in listing.get("dirs", []):
        out(f"  [D] {d}/")
    for f in listing.get("files", []):
        out(f"  [F] {f['name']}  {f['size']}{f['weight']}")
    if not listing.get("dirs") and not listing.get("files"):
        out("  (empty)")
    return 0


def _pull_one(flipper, flipper_path: str, local_path: str, out) -> None:
    """Pull one text file off the Flipper; raises FlipperError on failure."""
    _, ext = os.path.splitext(flipper_path.lower())
    if ext in BINARY_EXTENSIONS:
        raise FlipperError(
            f"cannot pull binary file {flipper_path!r} — pyFlipper's transfer "
            "is text-only and would corrupt it. Move binary files (.fap, .bin, "
            ".tar, …) with USB mass storage or qFlipper instead."
        )
    content = flipper.storage.read(flipper_path)
    _fail_if_error_text(content, f"read {flipper_path}")
    os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
    with open(local_path, "w", encoding="utf-8") as handle:
        handle.write(content)
    out(f"  pulled {flipper_path} -> {local_path} ({len(content)} bytes)")


def cmd_pull(flipper, args, out) -> int:
    """Download one file from the Flipper."""
    flipper_path = normalize_flipper_path(args.flipper_path)
    dest = local_dest(flipper_path, args.local)
    _pull_one(flipper, flipper_path, dest, out)
    return 0


def cmd_push(flipper, args, out) -> int:
    """Upload one local text file to the Flipper."""
    flipper_path = normalize_flipper_path(args.flipper_path)
    if not os.path.isfile(args.local):
        raise FlipperError(f"local file not found: {args.local}")
    _, ext = os.path.splitext(flipper_path.lower())
    if ext in BINARY_EXTENSIONS:
        raise FlipperError(
            f"cannot push binary file {flipper_path!r} — pyFlipper's transfer "
            "is text-only. Install .fap/.bin files with qFlipper or USB mass "
            "storage instead."
        )
    try:
        with open(args.local, "r", encoding="utf-8") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise FlipperError(
            f"{args.local} is not a text file (not valid UTF-8) — pyFlipper "
            "can only push text files. Use qFlipper or USB mass storage for "
            "binary files."
        ) from exc
    if len(text) > 900:
        out(f"  pushing {len(text)} bytes at ~900 B/s — this takes ~{len(text) / 900:.0f}s…")
    flipper.storage.write.file(text=text, path=flipper_path)
    out(f"  pushed {args.local} -> {flipper_path} ({len(text)} bytes)")
    return 0


def _walk_text_files(flipper, root: str):
    """Yield (flipper_path, size_bytes) for every text file under ``root``.

    Uses ``storage.tree`` (recursive) and skips binary extensions.
    """
    try:
        listing = flipper.storage.tree(root)
    except Exception as exc:  # noqa: BLE001 — a missing dir is not fatal
        raise FlipperError(f"could not list {root}: {exc}") from exc
    for entry in listing.get("files", []):
        name = entry["name"]
        if not is_text_file(name):
            continue
        yield f"{root.rstrip('/')}/{name}", entry.get("size", 0)


def cmd_backup(flipper, args, out) -> int:
    """Back up saved cards/remotes to a local directory.

    Default: the five saved-data dirs (/ext/nfc, /ext/subghz, /ext/rfid,
    /ext/infrared, /ext/ibutton), mirrored into ``<dest>/nfc/`` etc.
    ``--all`` backs up the whole /ext text tree instead. ``--full`` creates
    a device-side .tar via ``update.backup`` and tells the user how to fetch
    it — pyFlipper cannot transfer the binary .tar itself.
    """
    dest = args.dest or backup_dir_name()
    if getattr(args, "full", False):
        tar_path = f"/ext/flipper-backup-{timestamp()}.tar"
        flipper.update.backup(tar_path)
        out(f"Full backup written on the Flipper: {tar_path}")
        out("pyFlipper cannot download binary files, so fetch it yourself:")
        out("  - plug the Flipper in by USB and use mass-storage mode, or")
        out("  - use qFlipper (Backup) to download it.")
        return 0
    dirs = [normalize_flipper_path(d) for d in (args.dirs or [])]
    if getattr(args, "all", False):
        dirs = ["/ext"]
    elif not dirs:
        dirs = list(BACKUP_DIRS)
    os.makedirs(dest, exist_ok=True)
    pulled = 0
    skipped = 0
    for root in dirs:
        for flipper_path, _size in _walk_text_files(flipper, root):
            rel = flipper_path[len("/ext/"):] if flipper_path.startswith("/ext/") else flipper_path.lstrip("/")
            local_path = safe_join(dest, rel)
            try:
                _pull_one(flipper, flipper_path, local_path, out)
                pulled += 1
            except FlipperError as exc:
                skipped += 1
                out(f"  skipped {flipper_path}: {exc}")
    out(f"Backup done: {pulled} file(s) in {dest}" + (f", {skipped} skipped" if skipped else ""))
    return 0


def cmd_nfc_scan(flipper, args, out) -> int:
    """Scan for an NFC tag and report the detected protocols."""
    seconds = getattr(args, "seconds", 5)
    out(f"Scanning for NFC tags ({seconds}s) — hold a tag to the Flipper…")
    result = flipper.nfc.scan(timeout=seconds)
    if not result:
        out("No tag detected.")
        return 1
    out("Tag detected: " + ", ".join(result.get("protocols", [])))
    return 0


def cmd_nfc_dump(flipper, args, out) -> int:
    """Dump the tag on the reader to a .nfc file and pull it to the phone.

    The dump is written on the Flipper first, then pulled over the text
    transfer path. Mifare Classic needs its keys in the per-UID cache
    (written by the GUI after a successful read); without them the firmware
    reports "failed to read" and the command fails honestly.
    """
    ts = timestamp()
    flipper_path = f"/ext/nfc/dump-{ts}.nfc"
    protocol = getattr(args, "protocol", None)
    key = getattr(args, "key", None)
    timeout_ms = getattr(args, "timeout", 5000)
    out("Dumping tag — hold it to the Flipper…")
    result = flipper.nfc.dump(file=flipper_path, protocol=protocol, key=key, timeout=timeout_ms)
    if result:
        _fail_if_error_text(result, "nfc dump")
        out(f"  flipper: {result.strip()}")
    dest = local_dest(flipper_path, args.out)
    _pull_one(flipper, flipper_path, dest, out)
    out(f"NFC dump saved to {dest}")
    return 0


def cmd_nfc_emulate(flipper, args, out) -> int:
    """Emulate a saved .nfc file for N seconds."""
    flipper_path = normalize_flipper_path(args.file)
    seconds = getattr(args, "seconds", 10)
    out(f"Emulating {flipper_path} for {seconds}s…")
    result = flipper.nfc.emulate(file=flipper_path, timeout=seconds)
    if result:
        out(f"  {result.strip()}")
    out("Done.")
    return 0


def cmd_subghz_capture(flipper, args, out) -> int:
    """Listen on a Sub-GHz frequency and save whatever is received.

    pyFlipper's rx returns the firmware's raw decoded output (it does not
    parse it into structured records). The raw output is saved verbatim, and
    any new .sub files that appeared in /ext/subghz during the capture are
    reported too.
    """
    freq = getattr(args, "freq", 433920000)
    seconds = getattr(args, "seconds", 10)
    raw = getattr(args, "raw", False)
    device = getattr(args, "device", 0)
    try:
        before = {f["name"] for f in flipper.storage.list("/ext/subghz").get("files", [])}
    except Exception:  # noqa: BLE001 — best effort only
        before = set()
    out(f"Listening on {freq} Hz for {seconds}s…")
    result = flipper.subghz.rx(frequency=freq, device=device, raw=raw, timeout=seconds)
    dest = local_dest(f"subghz-capture-{timestamp()}.txt", args.out)
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    with open(dest, "w", encoding="utf-8") as handle:
        handle.write(result or "")
    out(f"Captured output saved to {dest}")
    if result:
        out("--- received ---")
        out(result.strip())
    try:
        after = {f["name"] for f in flipper.storage.list("/ext/subghz").get("files", [])}
    except Exception:  # noqa: BLE001 — best effort only
        after = set()
    for name in sorted(after - before):
        out(f"  new file on Flipper: /ext/subghz/{name} (pull it with `flipper pull`)")
    return 0


def cmd_subghz_replay(flipper, args, out) -> int:
    """Replay a saved .sub file from the Flipper (transmit)."""
    flipper_path = normalize_flipper_path(args.file)
    repeat = getattr(args, "repeat", 1)
    device = getattr(args, "device", 0)
    out(f"Replaying {flipper_path} x{repeat} (device {device})…")
    result = flipper.subghz.tx_from_file(flipper_path, repeat=repeat, device=device)
    if result:
        out(f"  {result.strip()}")
    out("Done.")
    return 0


def cmd_subghz_tx(flipper, args, out) -> int:
    """Transmit a raw hex key on a Sub-GHz frequency."""
    freq = getattr(args, "freq", 433920000)
    count = getattr(args, "count", 10)
    device = getattr(args, "device", 0)
    out(f"Transmitting {args.hex_key} on {freq} Hz x{count} (device {device})…")
    result = flipper.subghz.tx(args.hex_key, frequency=freq, count=count, device=device)
    if result:
        out(f"  {result.strip()}")
    out("Done.")
    return 0


def cmd_reboot(flipper, _args, out) -> int:
    """Reboot the Flipper."""
    flipper.power.reboot()
    out("Flipper rebooting.")
    return 0


def cmd_press(flipper, args, out) -> int:
    """Send a button press to the Flipper (up/down/left/right/back/ok).

    Drives the Flipper's own UI from the terminal — e.g. dismiss a dialog or
    navigate menus without touching the device. Uses pyFlipper's ``input send``
    (serial CLI), the same key control the lomalkin protobuf tools expose.
    """
    key = args.key
    press_type = getattr(args, "type", "short")
    if key not in ("up", "down", "left", "right", "back", "ok"):
        raise FlipperError(f"key must be one of up/down/left/right/back/ok, got {key!r}")
    if press_type not in ("press", "release", "short", "long"):
        raise FlipperError(f"type must be one of press/release/short/long, got {press_type!r}")
    flipper.input.send(key, press_type)
    out(f"Sent {key} ({press_type}).")
    return 0
