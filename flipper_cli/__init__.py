"""flipper-cli — a command-line tool for the Flipper Zero, built for Termux.

Drives a Flipper Zero over USB serial through pyFlipper. The Termux path is
the OTGSerial2WebSocket bridge (websocket); a plain serial port and a TCP
bridge are also supported. Python only, stdlib + pyFlipper.
"""

__version__ = "0.3.1"
__pyflipper__ = "0.22"  # pyFlipper version this was built and tested against
