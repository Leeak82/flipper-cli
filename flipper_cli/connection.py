"""Connection handling: resolve the transport and open a PyFlipper.

The Termux path is the websocket bridge (OTGSerial2WebSocket on the phone,
default ``ws://localhost:1337``). A plain serial port and a TCP bridge are
also supported for desktop use. Exactly one transport is used; precedence is
explicit flag > environment variable > built-in default.

pyFlipper connects in its constructor and reads the welcome banner, which can
block indefinitely on a half-open websocket. Construction therefore runs in a
daemon thread with a hard timeout so a dead bridge fails fast instead of
hanging the CLI.
"""

import os
import threading

from .errors import FlipperError, NotConnectedError

DEFAULT_WS_URL = "ws://localhost:1337"  # OTGSerial2WebSocket default port
DEFAULT_SERIAL = "/dev/ttyACM0"
CONNECT_TIMEOUT = 15  # seconds to wait for the Flipper to answer


def resolve_transport(args) -> tuple[str, str]:
    """Pick the transport from CLI flags, then env, then the default.

    Returns ``(kind, value)`` where kind is one of ``"ws"``, ``"serial"``,
    ``"tcp"``.
    """
    if getattr(args, "ws", None):
        return "ws", args.ws
    if getattr(args, "serial", None):
        return "serial", args.serial
    if getattr(args, "tcp", None):
        return "tcp", args.tcp
    if os.environ.get("FLIPPER_WS"):
        return "ws", os.environ["FLIPPER_WS"]
    if os.environ.get("FLIPPER_SERIAL"):
        return "serial", os.environ["FLIPPER_SERIAL"]
    if os.environ.get("FLIPPER_TCP"):
        return "tcp", os.environ["FLIPPER_TCP"]
    return "ws", DEFAULT_WS_URL


def describe_transport(kind: str, value: str) -> str:
    """Human-readable description of a transport, for status/error output."""
    if kind == "ws":
        return f"websocket {value} (OTGSerial2WebSocket bridge)"
    if kind == "serial":
        return f"serial port {value}"
    return f"TCP {value}"


def connect(kind: str, value: str, timeout: float = CONNECT_TIMEOUT):
    """Open a PyFlipper on the given transport, or raise NotConnectedError.

    ``pyflipper`` is imported lazily so ``flipper --help`` works even before
    the library is installed.
    """
    try:
        from pyflipper import PyFlipper
    except ImportError as exc:
        raise FlipperError(
            "pyflipper is not installed. Install it first:\n"
            "  pip install pyflipper\n"
            "In Termux:  pkg install python && pip install pyflipper"
        ) from exc

    kwargs = {"ws": value} if kind == "ws" else (
        {"com": value} if kind == "serial" else {"tcp": value}
    )
    result: dict = {}

    def _build() -> None:
        try:
            result["flipper"] = PyFlipper(**kwargs)
        except Exception as exc:  # noqa: BLE001 — surfaced as a clean error
            result["error"] = exc

    thread = threading.Thread(target=_build, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise NotConnectedError(
            f"Timed out after {timeout:.0f}s waiting for the Flipper on "
            f"{describe_transport(kind, value)}.\n"
            "Is the Flipper plugged in and the bridge app running? "
            "See `flipper --help` / README for the Termux setup steps."
        )
    if "error" in result:
        exc = result["error"]
        raise NotConnectedError(
            f"Could not connect to the Flipper on "
            f"{describe_transport(kind, value)}: {exc}\n"
            "Check the Flipper is plugged in via OTG, the bridge app "
            "(OTGSerial2WebSocket) is running, and the address is right."
        ) from exc
    return result["flipper"]


def close(flipper) -> None:
    """Best-effort close of the underlying transport."""
    try:
        wrapper = getattr(flipper, "_serial_wrapper", None)
        if wrapper is not None:
            wrapper.close()
    except Exception:  # noqa: BLE001, S110 — closing must never raise
        pass


class LazyFlipper:
    """A Flipper that connects on first use, not at construction.

    The menu uses this so it can open without a Flipper attached: offline
    commands (CAN decode/calc) never touch it, and the first Flipper command
    triggers the real connect. Attribute access proxies to the live
    PyFlipper once connected. ``_serial_wrapper`` raises AttributeError
    until connected, so :func:`close` is a no-op for a never-used lazy
    Flipper.
    """

    def __init__(self, connect_fn):
        object.__setattr__(self, "_connect_fn", connect_fn)
        object.__setattr__(self, "_flipper", None)

    def _get(self):
        flipper = object.__getattribute__(self, "_flipper")
        if flipper is None:
            flipper = object.__getattribute__(self, "_connect_fn")()
            object.__setattr__(self, "_flipper", flipper)
        return flipper

    def __getattr__(self, name):
        if name == "_serial_wrapper":
            raise AttributeError(name)
        return getattr(self._get(), name)

    @property
    def connected(self) -> bool:
        return object.__getattribute__(self, "_flipper") is not None
