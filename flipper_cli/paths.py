"""Path helpers: Flipper-side paths, backup names, local destinations.

Pure functions — no device access, fully unit-testable.
"""

import os
import re
from datetime import datetime

# The on-device directories that hold saved cards and remotes. These are the
# ones `flipper backup` copies by default. Every file in them is a text
# format (.nfc / .sub / .rfid / .ir / .ibtn), which is what pyFlipper's
# text-only storage.read can transfer.
BACKUP_DIRS = ("/ext/nfc", "/ext/subghz", "/ext/rfid", "/ext/infrared", "/ext/ibutton")

# Extensions pyFlipper can transfer safely (text formats). Binary files
# (.fap, .bin, .png, .wav, .tar) are corrupted by storage.read's text
# decoding, so backup/push refuse them rather than silently mangling them.
TEXT_EXTENSIONS = {".nfc", ".sub", ".rfid", ".ir", ".ibtn", ".txt", ".md", ".json", ".csv", ".log"}


def normalize_flipper_path(path: str) -> str:
    """Normalise a user-supplied Flipper path to an absolute /ext path.

    Accepts ``nfc/card.nfc``, ``/ext/nfc/card.nfc`` and ``ext/nfc/card.nfc``;
    rejects anything that escapes /ext (``..``) and anything not under /ext
    or /int. Returns the cleaned absolute path.
    """
    if not path:
        raise ValueError("empty path")
    path = path.strip().replace("\\", "/")
    if path.startswith("/"):
        cleaned = path
    elif path.startswith("ext/") or path.startswith("int/"):
        cleaned = "/" + path
    else:
        cleaned = "/ext/" + path
    parts = []
    for part in cleaned.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"path escapes its root: {path!r}")
        parts.append(part)
    if not parts:
        raise ValueError(f"empty path: {path!r}")
    if parts[0] not in ("ext", "int"):
        raise ValueError(f"path must be under /ext or /int: {path!r}")
    return "/" + "/".join(parts)


def is_text_file(name: str) -> bool:
    """True if the filename looks like a text format pyFlipper can transfer."""
    _, ext = os.path.splitext(name.lower())
    return ext in TEXT_EXTENSIONS


def timestamp() -> str:
    """Compact local timestamp used in backup dir and dump filenames."""
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def backup_dir_name(when: str | None = None) -> str:
    """Default backup directory name, e.g. ``flipper-backup-20261128-130500``."""
    return f"flipper-backup-{when or timestamp()}"


def dump_file_name(prefix: str, ext: str, when: str | None = None) -> str:
    """Default local filename for a dump/capture, e.g. ``nfc-dump-20261128-130500.nfc``."""
    return f"{prefix}-{when or timestamp()}{ext}"


def local_dest(flipper_path: str, dest: str | None, cwd: str | None = None) -> str:
    """Resolve where a pulled file lands locally.

    - ``dest`` given and is a directory -> ``dest/<basename>``
    - ``dest`` given and is a file path -> ``dest`` itself
    - ``dest`` omitted -> ``./<basename>``
    """
    base = os.path.basename(flipper_path.rstrip("/"))
    if dest:
        if dest.endswith("/") or os.path.isdir(dest):
            return os.path.join(dest, base)
        return dest
    return os.path.join(cwd or ".", base)


def flipper_dir_for_local(local_path: str) -> str:
    """Mirror a local backup file's relative path under a Flipper dir.

    ``flipper-backup-…/nfc/card.nfc`` -> ``/ext/nfc/card.nfc`` is handled by
    the backup walker; this helper is for the reverse direction (a local
    file's name under its parent dir).
    """
    return os.path.basename(local_path)


def safe_join(root: str, *parts: str) -> str:
    """Join path parts under ``root`` and refuse any escape (``..``)."""
    joined = os.path.normpath(os.path.join(root, *parts))
    root_abs = os.path.abspath(root)
    if os.path.commonpath([root_abs, os.path.abspath(joined)]) != root_abs:
        raise ValueError(f"path escapes {root!r}: {joined!r}")
    return joined


def parse_size_weight(size: int, weight: str) -> int:
    """Convert a pyFlipper ``{'size': N, 'weight': 'KB'|'MB'|'B'}`` to bytes.

    The firmware reports sizes in KiB-style units; pyFlipper already gives
    the numeric part, so this is just unit conversion for display/summing.
    """
    multipliers = {"B": 1, "KB": 1024, "MB": 1024 * 1024, "GB": 1024 ** 3}
    return size * multipliers.get(weight.upper(), 1)


def looks_like_error(text: str) -> bool:
    """True if a Flipper reply looks like a failure rather than data.

    Matches the firmware's error shape (``<word> error: <message>``, the same
    pattern pyFlipper's own error handler uses) plus common failure phrases.
    File content in Flipper text formats does not contain these phrases.
    """
    if not text:
        return False
    return bool(
        re.search(r"\berror\s*:|failed to|not found|no such|invalid|denied",
                  text, re.IGNORECASE)
    )
