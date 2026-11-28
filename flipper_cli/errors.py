"""Errors raised by flipper-cli."""


class FlipperError(Exception):
    """Any failure talking to the Flipper or carrying out a command.

    The message is user-facing: it is printed as-is and the CLI exits 1.
    """


class NotConnectedError(FlipperError):
    """No Flipper could be reached on the configured transport."""
