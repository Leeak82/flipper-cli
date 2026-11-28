"""Tests for flipper-cli. No Flipper hardware required.

A FakeFlipper mimics the pyFlipper API surface the commands use. Tests cover:
- path helpers (normalisation, escapes, backup naming, destinations)
- argument parsing (--help for every command, bad input rejected)
- transport resolution (flags > env > default)
- every command against the fake (logic proven without hardware)
- graceful failure when no Flipper is reachable (real connect code, closed port)

Run:  python -m pytest tests/   (or: python -m unittest discover -s tests)
"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flipper_cli import cli, paths
from flipper_cli.connection import connect, resolve_transport
from flipper_cli.errors import FlipperError, NotConnectedError
from flipper_cli.menu import run_menu


# ---------------------------------------------------------------- fake Flipper
class _FakeWrite:
    def __init__(self, storage):
        self._storage = storage
        self.written = {}  # flipper path -> text

    def file(self, text, path):
        self.written[path] = text
        self._storage.files[path] = text


class _FakeStorage:
    def __init__(self):
        self.files = {
            "/ext/nfc/card1.nfc": "Filetype: Flipper NFC device\nUID: 04 11 22 33\n",
            "/ext/nfc/card2.nfc": "Filetype: Flipper NFC device\nUID: 04 44 55 66\n",
            "/ext/subghz/remote.sub": "Filetype: Flipper SubGhz Key File\n",
            "/ext/rfid/tag.rfid": "Filetype: Flipper RFID key\n",
            "/ext/infrared/tv.ir": "Filetype: IR signals file\n",
            "/ext/ibutton/key.ibtn": "Filetype: Flipper iButton key\n",
            "/ext/nfc/photo.png": "\x89PNG binary",
        }
        self.write = _FakeWrite(self)
        self.backed_up = []

    def _children(self, path):
        dirs, files = set(), []
        prefix = path.rstrip("/") + "/"
        for fp, content in self.files.items():
            if not fp.startswith(prefix):
                continue
            rest = fp[len(prefix):]
            if "/" in rest:
                dirs.add(rest.split("/")[0])
            else:
                files.append({"name": rest, "size": len(content), "weight": "B"})
        return sorted(dirs), sorted(files, key=lambda f: f["name"])

    def list(self, path):
        dirs, files = self._children(path)
        return {"dirs": dirs, "files": files}

    def tree(self, path):
        # Recursive: same shape, flattened with subdir files included by name.
        dirs, files = self._children(path)
        out_files = list(files)
        for d in dirs:
            sub = self.tree(f"{path.rstrip('/')}/{d}")
            for f in sub["files"]:
                out_files.append({"name": f"{d}/{f['name']}", "size": f["size"], "weight": f["weight"]})
        return {"dirs": dirs, "files": out_files}

    def read(self, file):
        if file not in self.files:
            return "Storage error: file not found"
        return self.files[file]

    def info(self, fs):
        return {"Label": "FLIPPER SD", "Free": "14 GB", "Total": "16 GB"}

    def mkdir(self, d):
        pass


class _FakeNFC:
    def __init__(self, storage):
        self._storage = storage
        self.tag_present = True
        self.dump_text = "dump ok"

    def scan(self, timeout=5, tree=False):
        if not self.tag_present:
            return None
        return {"protocols": ["Mifare Classic"], "raw": "Protocols detected: Mifare Classic"}

    def dump(self, file=None, protocol=None, key=None, timeout=5000):
        if not self.tag_present:
            return "failed to read"
        self._storage.files[file] = "Filetype: Flipper NFC device\nUID: 04 11 22 33\n"
        return "Saved to " + file

    def emulate(self, file, timeout=10):
        return f"emulating {file}"


class _FakeSubghz:
    def __init__(self, storage):
        self._storage = storage
        self.received = "Decoded: Princeton 433.92MHz, key 0x1234\n"

    def rx(self, frequency=433920000, device=0, raw=False, timeout=5):
        # Simulate the firmware saving a capture while listening.
        self._storage.files["/ext/subghz/captured.sub"] = "Filetype: Flipper SubGhz Key File\n"
        return self.received

    def tx_from_file(self, file_name, repeat=1, device=0):
        return f"transmitted {file_name} x{repeat}"

    def tx(self, hex_key, frequency=433920000, te=403, count=10, device=0):
        return f"transmitted {hex_key} x{count}"


class _FakeUpdate:
    def __init__(self):
        self.backups = []

    def backup(self, dest_tar_file):
        assert dest_tar_file.endswith(".tar")
        self.backups.append(dest_tar_file)


class _FakeInfo:
    def device_info(self):
        return {"firmware": "1.3.4", "model": "Flipper Zero", "hardware": "12"}

    def power_info(self):
        return {"battery": "87%", "charging": False}


class _FakeInput:
    def __init__(self):
        self.sent = []

    def send(self, key, type):
        self.sent.append((key, type))


class _FakePower:
    def __init__(self):
        self.rebooted = False

    def reboot(self):
        self.rebooted = True


class FakeFlipper:
    """Mimics the pyFlipper attributes the CLI touches."""

    def __init__(self):
        self.storage = _FakeStorage()
        self.nfc = _FakeNFC(self.storage)
        self.subghz = _FakeSubghz(self.storage)
        self.update = _FakeUpdate()
        self.info = _FakeInfo()
        self.input = _FakeInput()
        self.power = _FakePower()
        self._serial_wrapper = mock.Mock()


def _out_lines():
    buf = io.StringIO()
    return buf, lambda s="": buf.write(str(s) + "\n")


# ---------------------------------------------------------------- path helpers
class TestPaths(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(paths.normalize_flipper_path("nfc/card.nfc"), "/ext/nfc/card.nfc")
        self.assertEqual(paths.normalize_flipper_path("/ext/nfc/card.nfc"), "/ext/nfc/card.nfc")
        self.assertEqual(paths.normalize_flipper_path("ext/nfc/card.nfc"), "/ext/nfc/card.nfc")
        self.assertEqual(paths.normalize_flipper_path("/int/update.fuf"), "/int/update.fuf")
        self.assertEqual(paths.normalize_flipper_path("/ext"), "/ext")

    def test_normalize_rejects_escape(self):
        for bad in ("../etc/passwd", "/ext/../etc", "nfc/../../x", "", "/foo/bar"):
            with self.assertRaises(ValueError, msg=bad):
                paths.normalize_flipper_path(bad)

    def test_is_text_file(self):
        for name in ("card.nfc", "remote.sub", "tag.rfid", "tv.ir", "key.ibtn", "notes.txt"):
            self.assertTrue(paths.is_text_file(name), name)
        for name in ("app.fap", "firmware.bin", "photo.png", "backup.tar", "sound.wav"):
            self.assertFalse(paths.is_text_file(name), name)

    def test_backup_dir_name(self):
        name = paths.backup_dir_name("20261128-130500")
        self.assertEqual(name, "flipper-backup-20261128-130500")
        self.assertTrue(paths.backup_dir_name().startswith("flipper-backup-20"))

    def test_local_dest(self):
        self.assertEqual(paths.local_dest("/ext/nfc/card.nfc", None), os.path.join(".", "card.nfc"))
        self.assertEqual(paths.local_dest("/ext/nfc/card.nfc", "/tmp/out/"), "/tmp/out/card.nfc")
        self.assertEqual(paths.local_dest("/ext/nfc/card.nfc", "/tmp/out/card2.nfc"), "/tmp/out/card2.nfc")

    def test_safe_join_rejects_escape(self):
        with self.assertRaises(ValueError):
            paths.safe_join("/tmp/root", "../evil.txt")

    def test_looks_like_error(self):
        self.assertTrue(paths.looks_like_error("Storage error: file not found"))
        self.assertTrue(paths.looks_like_error("failed to read"))
        self.assertFalse(paths.looks_like_error("Filetype: Flipper NFC device\nUID: 04 11"))
        self.assertFalse(paths.looks_like_error(""))


# ---------------------------------------------------------------- arg parsing
class TestArgParse(unittest.TestCase):
    def test_help_for_every_command(self):
        parser = cli.build_parser()
        # Top level + every (sub)command must accept --help (exit 0).
        for argv in (
            [], ["connect"], ["info"], ["ls"], ["pull", "a", "b"], ["push", "a", "b"],
            ["backup"], ["nfc", "scan"], ["nfc", "dump"], ["nfc", "emulate", "x"],
            ["subghz", "capture"], ["subghz", "replay", "x"], ["subghz", "tx", "DEAD"],
            ["press", "ok"], ["reboot"], ["menu"],
            ["can", "decode", "x"], ["can", "calc", "0C", "1A"],
        ):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args([*argv, "--help"])
            self.assertEqual(ctx.exception.code, 0, argv)

    def test_bad_input_rejected(self):
        parser = cli.build_parser()
        for argv in (
            ["nope"], ["pull"], ["push", "only-one"], ["press", "middle"],
            ["press", "ok", "--type", "tap"], ["subghz", "replay", "x", "--device", "3"],
            ["nfc"], ["subghz"],
        ):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(argv)
            self.assertNotEqual(ctx.exception.code, 0, argv)

    def test_transport_resolution(self):
        ns = cli.build_parser().parse_args(["--ws", "ws://1.2.3.4:1337", "info"])
        self.assertEqual(resolve_transport(ns), ("ws", "ws://1.2.3.4:1337"))
        ns = cli.build_parser().parse_args(["--serial", "/dev/ttyACM1", "info"])
        self.assertEqual(resolve_transport(ns), ("serial", "/dev/ttyACM1"))
        with mock.patch.dict(os.environ, {"FLIPPER_WS": "ws://10.0.0.2:1337"}, clear=True):
            ns = cli.build_parser().parse_args(["info"])
            self.assertEqual(resolve_transport(ns), ("ws", "ws://10.0.0.2:1337"))
        with mock.patch.dict(os.environ, {}, clear=True):
            ns = cli.build_parser().parse_args(["info"])
            self.assertEqual(resolve_transport(ns), ("ws", "ws://localhost:1337"))


# ---------------------------------------------------------------- commands
class TestCommands(unittest.TestCase):
    def setUp(self):
        self.flipper = FakeFlipper()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_connect_and_info(self):
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["connect"]), self.flipper, out), 0)
        self.assertIn("Flipper Zero", buf.getvalue())
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["info"]), self.flipper, out), 0)
        self.assertIn("firmware", buf.getvalue())
        self.assertIn("battery", buf.getvalue())
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["info", "--json"]), self.flipper, out), 0)
        json.loads(buf.getvalue())  # must be valid JSON

    def test_ls(self):
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["ls", "/ext/nfc"]), self.flipper, out), 0)
        self.assertIn("card1.nfc", buf.getvalue())
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["ls", "/ext/nfc", "--json"]), self.flipper, out), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["path"], "/ext/nfc")

    def test_pull_and_push(self):
        dest = os.path.join(self.tmp.name, "card1.nfc")
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["pull", "/ext/nfc/card1.nfc", dest]), self.flipper, out), 0)
        with open(dest) as fh:
            self.assertIn("UID: 04 11 22 33", fh.read())
        # push it back under a new name
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["push", dest, "/ext/nfc/card1-copy.nfc"]), self.flipper, out), 0)
        self.assertIn("/ext/nfc/card1-copy.nfc", self.flipper.storage.write.written)
        # binary pull refused
        with self.assertRaises(FlipperError):
            cli._dispatch(cli.build_parser().parse_args(["pull", "/ext/nfc/photo.png"]), self.flipper, out)
        # binary local file refused on push
        bin_path = os.path.join(self.tmp.name, "app.fap")
        with open(bin_path, "wb") as fh:
            fh.write(b"\x7fELF\x00\x01\x02\xff\xfe")
        with self.assertRaises(FlipperError):
            cli._dispatch(cli.build_parser().parse_args(["push", bin_path, "/ext/apps/app.fap"]), self.flipper, out)
        # missing local file refused
        with self.assertRaises(FlipperError):
            cli._dispatch(cli.build_parser().parse_args(["push", "/nope/missing.txt", "/ext/x.txt"]), self.flipper, out)

    def test_backup(self):
        dest = os.path.join(self.tmp.name, "bk")
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["backup", dest]), self.flipper, out), 0)
        # six text files pulled (binary photo.png skipped), mirrored structure
        self.assertTrue(os.path.isfile(os.path.join(dest, "nfc", "card1.nfc")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "subghz", "remote.sub")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "ibutton", "key.ibtn")))
        self.assertFalse(os.path.exists(os.path.join(dest, "nfc", "photo.png")))
        self.assertIn("6 file(s)", buf.getvalue())
        # --full creates a device-side tar and explains the fetch
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["backup", "--full"]), self.flipper, out), 0)
        self.assertEqual(len(self.flipper.update.backups), 1)
        self.assertTrue(self.flipper.update.backups[0].endswith(".tar"))
        self.assertIn("mass-storage", buf.getvalue())

    def test_nfc(self):
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["nfc", "scan"]), self.flipper, out), 0)
        self.assertIn("Mifare Classic", buf.getvalue())
        self.flipper.nfc.tag_present = False
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["nfc", "scan"]), self.flipper, out), 1)
        self.assertIn("No tag", buf.getvalue())
        # dump failure is honest, not faked
        with self.assertRaises(FlipperError):
            cli._dispatch(cli.build_parser().parse_args(["nfc", "dump"]), self.flipper, out)
        self.flipper.nfc.tag_present = True
        dest = os.path.join(self.tmp.name, "dump.nfc")
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["nfc", "dump", "--out", dest]), self.flipper, out), 0)
        self.assertTrue(os.path.isfile(dest))
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["nfc", "emulate", "/ext/nfc/card1.nfc"]), self.flipper, out), 0)

    def test_subghz(self):
        dest = os.path.join(self.tmp.name, "cap.txt")
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["subghz", "capture", "--out", dest]), self.flipper, out), 0)
        with open(dest) as fh:
            self.assertIn("Princeton", fh.read())
        self.assertIn("new file on Flipper", buf.getvalue())  # captured.sub appeared
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["subghz", "replay", "/ext/subghz/remote.sub"]), self.flipper, out), 0)
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["subghz", "tx", "DEADBEEF"]), self.flipper, out), 0)

    def test_press_and_reboot(self):
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["press", "ok"]), self.flipper, out), 0)
        self.assertEqual(self.flipper.input.sent, [("ok", "short")])
        buf, out = _out_lines()
        self.assertEqual(cli._dispatch(cli.build_parser().parse_args(["reboot"]), self.flipper, out), 0)
        self.assertTrue(self.flipper.power.rebooted)


# ---------------------------------------------------------------- CAN decode
from flipper_cli import can as canmod


class TestCan(unittest.TestCase):
    def test_parse_candump(self):
        f = canmod.parse_line("(1700000000.123456) can0 7E8#04410C1AF8")
        self.assertEqual(f.can_id, 0x7E8)
        self.assertFalse(f.extended)
        self.assertEqual(f.data, bytes([0x04, 0x41, 0x0C, 0x1A, 0xF8]))
        self.assertAlmostEqual(f.timestamp, 1700000000.123456)
        self.assertEqual(f.interface, "can0")
        f = canmod.parse_line("123#DEADBEEF")
        self.assertEqual(f.can_id, 0x123)
        self.assertEqual(f.data, bytes.fromhex("DEADBEEF"))
        f = canmod.parse_line("12345678#01020304")
        self.assertEqual(f.can_id, 0x12345678)
        self.assertTrue(f.extended)

    def test_parse_id_data_and_space_separated(self):
        f = canmod.parse_line("ID: 0x2A6 DATA: 3C 80 00 17 04 00 00 00")
        self.assertEqual(f.can_id, 0x2A6)
        self.assertEqual(f.data, bytes([0x3C, 0x80, 0x00, 0x17, 0x04, 0x00, 0x00, 0x00]))
        f = canmod.parse_line("7E8 04 41 0C 1A F8")
        self.assertEqual(f.can_id, 0x7E8)
        self.assertEqual(f.data, bytes([0x04, 0x41, 0x0C, 0x1A, 0xF8]))

    def test_parse_csv_and_raw_hex(self):
        f = canmod.parse_line("1700000000.1,7E8,04410C1AF8")
        self.assertEqual(f.can_id, 0x7E8)
        self.assertEqual(f.data, bytes([0x04, 0x41, 0x0C, 0x1A, 0xF8]))
        f = canmod.parse_line("DEADBEEF")
        self.assertIsNone(f.can_id)
        self.assertEqual(f.data, bytes.fromhex("DEADBEEF"))
        self.assertIsNone(canmod.parse_line(""))
        self.assertIsNone(canmod.parse_line("# a comment"))
        self.assertIsNone(canmod.parse_line("not a can line at all"))

    def test_obd_decode_rpm_and_coolant(self):
        # 7E8 04 41 0C 1A F8 -> RPM ((0x1A*256)+0xF8)/4 = 6904/4 = 1726
        f = canmod.parse_line("7E8#04410C1AF8")
        decoded = canmod.decode_obd(f)
        self.assertEqual(decoded[0], 0x0C)
        self.assertEqual(decoded[1], "Engine RPM")
        self.assertEqual(decoded[2], 1726)
        self.assertEqual(decoded[3], "rpm")
        # 7E8 03 41 05 5A -> coolant temp 0x5A-40 = 50 C
        f = canmod.parse_line("7E8#0341055A")
        decoded = canmod.decode_obd(f)
        self.assertEqual(decoded[1], "Engine coolant temperature")
        self.assertEqual(decoded[2], 50)
        # non-OBD frame decodes to None
        f = canmod.parse_line("123#DEADBEEF")
        self.assertIsNone(canmod.decode_obd(f))

    def test_calc_pid(self):
        name, value, unit = canmod.calc_pid(0x0C, bytes([0x1A, 0xF8]))
        self.assertEqual((name, value, unit), ("Engine RPM", 1726, "rpm"))
        name, value, unit = canmod.calc_pid(0x0D, bytes([0x2A]))
        self.assertEqual((name, value, unit), ("Vehicle speed", 42, "km/h"))
        with self.assertRaises(ValueError):
            canmod.calc_pid(0xFF, bytes([0x00]))
        with self.assertRaises(ValueError):
            canmod.calc_pid(0x0C, bytes([0x1A]))  # needs 2 bytes

    def test_can_decode_command(self):
        path = os.path.join(tempfile.mkdtemp(), "capture.log")
        with open(path, "w") as fh:
            fh.write("(1700000000.1) can0 7E8#04410C1AF8\n")
            fh.write("(1700000000.2) can0 7E8#0341055A\n")
            fh.write("123#DEADBEEF\n")
            fh.write("this line is junk\n")
        buf, out = _out_lines()
        rc = cli.main(["can", "decode", path], out=out)
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("Engine RPM: 1726 rpm", text)
        self.assertIn("Engine coolant temperature: 50", text)
        self.assertIn("1 line(s) did not match", text)
        # --summary counts per ID
        buf, out = _out_lines()
        rc = cli.main(["can", "decode", path, "--summary"], out=out)
        self.assertEqual(rc, 0)
        self.assertIn("3 frame(s), 2 unique ID(s)", buf.getvalue())
        # --obd-only keeps just the OBD responses
        buf, out = _out_lines()
        rc = cli.main(["can", "decode", path, "--obd-only"], out=out)
        self.assertEqual(rc, 0)
        self.assertNotIn("DE AD BE EF", buf.getvalue())

    def test_can_calc_command(self):
        buf, out = _out_lines()
        rc = cli.main(["can", "calc", "0C", "1A", "F8"], out=out)
        self.assertEqual(rc, 0)
        self.assertIn("1726 rpm", buf.getvalue())
        buf, out = _out_lines()
        rc = cli.main(["can", "calc", "0D", "2A"], out=out)
        self.assertEqual(rc, 0)
        self.assertIn("42 km/h", buf.getvalue())
        # unknown PID / bad hex are clean errors, not tracebacks
        buf, out = _out_lines()
        rc = cli.main(["can", "calc", "FF", "00"], out=out)
        self.assertEqual(rc, 1)
        buf, out = _out_lines()
        rc = cli.main(["can", "calc", "0C", "ZZ"], out=out)
        self.assertEqual(rc, 2)

    def test_can_commands_are_offline(self):
        # `can` must not call connect — patch it to explode if touched.
        with mock.patch("flipper_cli.cli.connect",
                        side_effect=AssertionError("can must not connect")):
            rc = cli.main(["can", "calc", "0C", "1A", "F8"], out=lambda s="": None)
        self.assertEqual(rc, 0)


# ---------------------------------------------------------------- menu
def _scripted_inputs(values, echo=None):
    """Input function that returns the given values in order, then '0'.

    ``echo`` (an ``out`` callable) receives each prompt, mimicking how the
    real ``input()`` prints its prompt to the terminal.
    """
    it = iter(values)

    def _input(prompt=""):
        if echo is not None:
            echo(prompt)
        try:
            return next(it)
        except StopIteration:
            return "0"

    return _input


class TestMenu(unittest.TestCase):
    def setUp(self):
        self.flipper = FakeFlipper()

    def test_menu_renders_title_and_every_entry(self):
        buf, out = _out_lines()
        rc = run_menu(self.flipper, "websocket ws://localhost:1337 (test)",
                      out=out, prompt_fn=_scripted_inputs(["0"], echo=out))
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("FLIPPER CLI", text)
        self.assertIn("Link:", text)
        # Status is a coloured dot + word now, not a "Status:" label.
        self.assertIn("●", text)
        self.assertIn("Connected", text)
        for label in ("Connect", "Info", "List files", "Pull file", "Push file",
                      "Backup", "NFC scan", "NFC dump", "NFC emulate",
                      "Sub-GHz capture", "Sub-GHz replay", "Sub-GHz transmit",
                      "Press key", "Reboot", "CAN decode file",
                      "CAN calculate PID", "Exit"):
            self.assertIn(label, text, label)
        self.assertIn("Choose:", text)

    def test_menu_choice_runs_the_command_then_returns(self):
        # Pick 2 (Info), then 0 to leave. Info output must appear.
        buf, out = _out_lines()
        rc = run_menu(self.flipper, "test", out=out,
                      prompt_fn=_scripted_inputs(["2", "0"], echo=out))
        self.assertEqual(rc, 0)
        self.assertIn("firmware", buf.getvalue())
        # the menu is shown again after the command (loop)
        self.assertEqual(buf.getvalue().count("FLIPPER CLI"), 2)

    def test_menu_invalid_choice_reprompts(self):
        buf, out = _out_lines()
        rc = run_menu(self.flipper, "test", out=out,
                      prompt_fn=_scripted_inputs(["99", "0"], echo=out))
        self.assertEqual(rc, 0)
        self.assertIn("Unknown choice", buf.getvalue())

    def test_menu_eof_exits_cleanly(self):
        def _eof(_prompt=""):
            raise EOFError

        buf, out = _out_lines()
        rc = run_menu(self.flipper, "test", out=out, prompt_fn=_eof)
        self.assertEqual(rc, 0)

    def test_menu_pull_prompts_for_paths(self):
        dest = os.path.join(tempfile.mkdtemp(), "card1.nfc")
        buf, out = _out_lines()
        rc = run_menu(self.flipper, "test", out=out,
                      prompt_fn=_scripted_inputs(["4", "/ext/nfc/card1.nfc", dest, "0"], echo=out))
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(dest))

    def test_menu_subcommand_opens_menu(self):
        # `flipper menu` with a mocked connection and scripted "0" exits 0.
        with mock.patch("flipper_cli.cli.connect", return_value=self.flipper), \
                mock.patch("flipper_cli.menu.input", _scripted_inputs(["0"])):
            rc = cli.main(["menu"])
        self.assertEqual(rc, 0)

    def test_bare_flipper_opens_menu(self):
        # `flipper` with no command opens the menu (like typing `m`).
        with mock.patch("flipper_cli.cli.connect", return_value=self.flipper), \
                mock.patch("flipper_cli.menu.input", _scripted_inputs(["0"])):
            rc = cli.main([])
        self.assertEqual(rc, 0)


# ---------------------------------------------------------------- no hardware
class TestNoFlipper(unittest.TestCase):
    def test_connect_to_closed_port_fails_fast_and_clean(self):
        # Real connect code, no Flipper: websocket to a closed port must fail
        # with NotConnectedError (not a traceback, not a hang).
        with self.assertRaises(NotConnectedError):
            connect("ws", "ws://127.0.0.1:1", timeout=5)

    def test_connect_to_missing_serial_fails_clean(self):
        with self.assertRaises(NotConnectedError):
            connect("serial", "/dev/nonexistent-ttyACM99", timeout=5)

    def test_main_reports_not_connected(self):
        err = io.StringIO()
        with mock.patch("flipper_cli.cli.connect", side_effect=NotConnectedError("no flipper here")), \
                mock.patch("sys.stderr", err):
            rc = cli.main(["info"])
        self.assertEqual(rc, 1)
        self.assertIn("no flipper here", err.getvalue())

    def test_main_success_path_with_fake(self):
        with mock.patch("flipper_cli.cli.connect", return_value=FakeFlipper()):
            rc = cli.main(["info"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
