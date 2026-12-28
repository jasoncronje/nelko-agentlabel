"""Printer protocol, batching, the job lock and the journal, against fake printers.

The protocol cases mirror the tests of the original Swift tool, with the same byte vectors."""
from __future__ import annotations

import json
import sys

import pytest
from PIL import Image

from nelko_agentlabel import jobs, labels, printing, protocol, raster
from nelko_agentlabel.cli import main
from nelko_agentlabel.errors import EXIT_BUSY, EXIT_PRINTER, LabelError

READY = bytes([0x00, 0x0c, 0x01, 0x12, 0x03, 0x00, 0x03, 0x01, 0x12, 0x12, 0x15, 0x28, 0x0f, 0x0e, 0xed, 0x03])
BUSY = bytes([0x20, 0x0c, 0x01, 0x12, 0x03, 0x00, 0x03, 0x01, 0x12, 0x12, 0x15, 0x28, 0x0f, 0x0e, 0x0d, 0x22])


def framed(*head: int) -> bytes:
    """A valid P21 status frame from its first bytes."""
    body = bytes(head) + bytes(14 - len(head))
    crc = protocol.crc16(body)
    return body + bytes([crc >> 8, crc & 0xFF])


class Clock:
    """Time that only moves when something waits."""
    def __init__(self):
        self.time = 0.0

    def __call__(self) -> float:
        return self.time


class FakeP21:
    address = "AA:BB:CC:DD:EE:FF"

    def __init__(self, reply: bytes = READY, replies: list[bytes] | None = None, clock: Clock | None = None):
        self.reply, self.replies, self.clock = reply, list(replies or []), clock or Clock()
        self.written: list[bytes] = []
        self.closed = False
        self.fail_write_at: int | None = None

    def write(self, data: bytes) -> None:
        if self.fail_write_at is not None and len(self.written) == self.fail_write_at:
            raise protocol.printer_error("transfer_interrupted", "stopped", sent_bytes=0)
        self.written.append(data)

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        if timeout < 0.1:
            return b""
        return self.replies.pop(0) if self.replies else self.reply

    def idle(self, seconds: float) -> None:
        self.clock.time += seconds

    def close(self) -> None:
        self.closed = True


class FakePM220:
    """Answers the readiness query with the next status in `statuses` (then 0), and CONFIG? properly."""
    address = "PM220-UUID"
    CONFIG = b"CONFIG \x00\xcb" + bytes(8) + b"\r\n"

    def __init__(self, statuses: list[int] | None = None, clock: Clock | None = None):
        self.statuses, self.clock = list(statuses or []), clock or Clock()
        self.events: list[str] = []
        self.pending = b""
        self.remembered = False
        self.closed = False
        self.busy_after_print = False
        self.printed = False

    def write(self, data: bytes) -> None:
        if data == protocol.PM220_READY:
            self.events.append("ready?")
            if self.printed and self.busy_after_print:
                self.pending = b"\x20"
            else:
                self.pending = bytes([self.statuses.pop(0) if self.statuses else 0])
        elif data == protocol.CONFIG:
            self.events.append("config?")
            self.pending = self.CONFIG
        else:
            self.events.append(f"job:{len(data)}")
            self.printed = True

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        data, self.pending = self.pending, b""
        return data

    def idle(self, seconds: float) -> None:
        self.events.append(f"idle:{seconds:g}")
        self.clock.time += seconds

    def remember(self) -> None:
        self.remembered = True

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------- P21 protocol

def test_p21_status_checksum():
    connection = FakeP21()
    assert protocol.p21_status(connection) == READY
    assert connection.written == [protocol.P21_STATUS] == [bytes([0x1b, 0x21, 0x6f, 13, 10])]
    broken = bytearray(READY)
    broken[14] ^= 1
    with pytest.raises(LabelError) as error:
        protocol.p21_status(FakeP21(bytes(broken)))
    assert error.value.code == "printer_reply_invalid" and error.value.exit_code == EXIT_PRINTER


def test_p21_waits_for_busy_printer_without_resending():
    connection = FakeP21(replies=[BUSY, BUSY, READY])
    assert protocol.p21_ready_status(connection, connection.clock) == READY
    assert connection.written == [protocol.P21_STATUS] * 3


def test_p21_gives_up_on_a_printer_that_stays_busy():
    connection = FakeP21(BUSY)
    with pytest.raises(LabelError) as error:
        protocol.p21_ready_status(connection, connection.clock)
    assert error.value.code == "printer_busy" and error.value.exit_code == EXIT_BUSY
    assert set(connection.written) == {protocol.P21_STATUS}     # only questions, never a job


def test_p21_rejected_query_sends_nothing_more():
    connection = FakeP21(b"ERROR0")
    with pytest.raises(LabelError) as error:
        protocol.p21_info(connection)
    assert error.value.code == "printer_rejected"
    assert connection.written == [b"CONFIG?\r\n"]


def test_p21_silent_printer():
    with pytest.raises(LabelError) as error:
        protocol.p21_status(FakeP21(b""))
    assert error.value.code == "printer_no_response"


def test_p21_info_reads_roll_and_firmware():
    config = b"CONFIG \x00\xcb\x00\x00\x00\x01\x02\x03\x00\x00\r\n"
    assert len(config) == 19
    info = protocol.p21_info(FakeP21(replies=[config, READY]))
    assert info == {"printer": "p21", "dpi": 203, "firmware": "1.2.3", "status": 0, "ready": True, "roll": "40x14"}


def test_p21_roll_checks():
    assert protocol.p21_check(READY, 40, 14) == []
    with pytest.raises(LabelError) as error:
        protocol.p21_check(READY, 30, 12)
    assert error.value.code == "roll_mismatch" and "--size 40x14" in error.value.hint
    untagged = framed(0, 12)
    assert [w["code"] for w in protocol.p21_check(untagged, 40, 14)] == ["roll_unreadable"]
    with pytest.raises(LabelError) as error:
        protocol.p21_check(framed(0x04), 40, 14)
    assert error.value.code == "printer_not_ready"


def test_p21_after_send_accepts_busy_and_rejects_errors():
    protocol.p21_after_send(FakeP21(b""))       # no reply is fine
    protocol.p21_after_send(FakeP21(BUSY))      # so is a printer that started feeding
    with pytest.raises(LabelError) as error:
        protocol.p21_after_send(FakeP21(b"ERROR1"))
    assert error.value.code == "printer_rejected"
    with pytest.raises(LabelError) as error:
        protocol.p21_after_send(FakeP21(framed(0x08)))
    assert error.value.code == "printer_not_ready"


def test_p21_rotation_and_polarity():
    # Asymmetric corners expose both the turn direction and the bit polarity.
    mono = Image.new("1", (3, 8), 255)
    mono.putpixel((0, 0), 0)
    mono.putpixel((2, 7), 0)
    payload = raster.p21_payload(mono, 40, 14)
    start = payload.index(b"BITMAP 0,0,1,3,1,") + len(b"BITMAP 0,0,1,3,1,")
    assert payload[start:start + 3] == bytes([0xfe, 0xff, 0x7f])
    assert payload.endswith(b"\r\nPRINT 1\r\n")


def test_p21_captured_geometry():
    # Dimensions from the official app's Bluetooth capture for 14x40 stock.
    assert raster.raster_size("p21", 40, 14) == (284, 96)
    payload = raster.p21_payload(Image.new("1", (284, 96), 255), 40, 14)
    assert payload.startswith(b"\r\nSIZE 14.0 mm,40.0 mm\r\n")
    header = b"BITMAP 0,0,12,284,1,"
    assert len(payload) - payload.index(header) - len(header) == 3408 + len(b"\r\nPRINT 1\r\n")
    assert raster.raster_size("pm220", 50, 30) == (400, 240)


# ---------------------------------------------------------------- PM220 protocol

def test_chunks_preserve_every_byte():
    payload = bytes(index % 256 for index in range(11610))
    for size in (20, 185, 512, len(payload) + 1):
        parts = protocol.chunks(payload, size)
        assert all(0 < len(part) <= size for part in parts)
        assert b"".join(parts) == payload
        assert len(parts) == (len(payload) + size - 1) // size
    for size in (0, -1):
        with pytest.raises(LabelError):
            protocol.chunks(b"\x01", size)


def test_pm220_payload_is_plain_tspl():
    mono = Image.new("1", (8, 1), 255)
    mono.putpixel((0, 0), 0)
    payload = raster.pm220_payload(mono, 50, 30)
    assert payload.startswith(b"SIZE ")
    assert b"GAP" not in payload
    assert payload.endswith(b"\r\nPRINT 1,1\r\n")


def test_pm220_readiness_rejects_malformed_replies():
    assert protocol.decode_pm220_ready(b"\x00") == 0
    assert protocol.decode_pm220_ready(b"\x20") == 0x20
    for reply in (b"", b"\x00\x00"):
        with pytest.raises(LabelError):
            protocol.decode_pm220_ready(reply)


def test_pm220_settles_for_a_full_second_after_printing():
    connection = FakePM220([0x20, 0x20, 0])
    protocol.pm220_wait_ready(connection, True, connection.clock)
    assert connection.events[0] == "idle:2"
    assert connection.events.count("ready?") >= 7      # two busy, then ready held for one second of 0.25 s polls
    assert connection.clock.time >= 2 + 0.5 + 1


def test_pm220_config_must_be_203_dpi():
    assert protocol.pm220_config(FakePM220()) == FakePM220.CONFIG
    wrong = FakePM220()
    wrong.CONFIG = b"CONFIG \x01\x2c" + bytes(8) + b"\r\n"
    with pytest.raises(LabelError) as error:
        protocol.pm220_config(wrong)
    assert error.value.code == "printer_reply_invalid"


# ---------------------------------------------------------------- jobs

def test_job_lock_rejects_overlap_and_releases(tmp_path):
    with jobs.JobLock("pm220", tmp_path):
        assert jobs.lock_held("pm220", tmp_path)
        assert not jobs.lock_held("p21", tmp_path)       # the printers do not block each other
        with pytest.raises(LabelError) as error:
            with jobs.JobLock("pm220", tmp_path):
                pass
        assert error.value.code == "job_active" and error.value.exit_code == EXIT_BUSY
    assert not jobs.lock_held("pm220", tmp_path)


def art(tmp_path, name: str, size=(800, 480)):
    image = Image.new("L", size, 255)
    image.paste(0, (size[0] // 8, size[1] // 4, size[0] // 2, size[1] // 2))
    path = tmp_path / f"{name}.png"
    image.save(path)
    return path


def test_pm220_batch_uses_one_connection_and_waits_between_labels(tmp_path):
    connection = FakePM220()
    seen = []
    record = printing.send("pm220", (50, 30), [("one-1", art(tmp_path, "one")), ("two-2", art(tmp_path, "two"))],
                           connect=lambda printer, device: connection, directory=tmp_path, now=connection.clock,
                           on_transmitted=seen.append)
    kinds = [event.split(":")[0] for event in connection.events if not event.startswith("idle")]
    first, second = kinds.index("job"), len(kinds) - 1 - kinds[::-1].index("job")
    assert kinds[:first] == ["config?", "ready?"]                 # identity check, then ready before the first job
    assert set(kinds[first + 1:second]) == {"ready?"}             # settle, then ready, before the second
    assert kinds[second + 1:] and set(kinds[second + 1:]) == {"ready?"}   # and settle after the last
    assert kinds.count("job") == 2 and kinds.count("config?") == 1
    assert seen == ["one-1", "two-2"]
    assert record["state"] == "transmitted" and [label["state"] for label in record["labels"]] == ["transmitted"] * 2
    assert connection.remembered and connection.closed
    assert not jobs.lock_held("pm220", tmp_path)
    assert jobs.history(directory=tmp_path)[0]["id"] == record["id"]


def test_pm220_batch_stops_after_an_uncertain_first_label(tmp_path):
    connection = FakePM220()
    connection.busy_after_print = True
    with pytest.raises(LabelError) as error:
        printing.send("pm220", (50, 30), [("one-1", art(tmp_path, "one")), ("two-2", art(tmp_path, "two"))],
                      connect=lambda printer, device: connection, directory=tmp_path, now=connection.clock)
    assert error.value.code == "printer_busy"
    assert sum(event.startswith("job") for event in connection.events) == 1       # the second label never left
    assert error.value.details["transmitted"] == ["one-1"] and error.value.details["not_sent"] == ["two-2"]
    assert "not_sent" in error.value.hint
    saved = jobs.history(directory=tmp_path)[0]
    assert saved["state"] == "failed" and saved["error"]["code"] == "printer_busy"
    assert connection.closed and not jobs.lock_held("pm220", tmp_path)


def test_p21_batch_checks_the_roll_and_records_each_label(tmp_path):
    connection = FakeP21()
    paths = [("a-1", art(tmp_path, "a", (284, 96))), ("a-2", art(tmp_path, "a", (284, 96)))]
    record = printing.send("p21", (40, 14), paths, connect=lambda printer, device: connection,
                           directory=tmp_path, now=connection.clock)
    jobs_sent = [data for data in connection.written if data != protocol.P21_STATUS]
    assert len(jobs_sent) == 2 and jobs_sent[0] == jobs_sent[1] and jobs_sent[0].startswith(b"\r\nSIZE 14.0 mm,40.0 mm")
    assert connection.written[0] == protocol.P21_STATUS          # status before the first job
    assert record["device"] == "AA:BB:CC:DD:EE:FF" and record["labels"][0]["bytes"] == len(jobs_sent[0])


def test_p21_wrong_roll_sends_nothing(tmp_path):
    connection = FakeP21()
    with pytest.raises(LabelError) as error:
        printing.send("p21", (30, 12), [("a-1", art(tmp_path, "a", (204, 96)))],
                      connect=lambda printer, device: connection, directory=tmp_path, now=connection.clock)
    assert error.value.code == "roll_mismatch"
    assert set(connection.written) == {protocol.P21_STATUS}
    assert error.value.details["not_sent"] == ["a-1"] and error.value.details["transmitted"] == []


def test_interrupted_transfer_is_uncertain_and_never_retried(tmp_path):
    connection = FakeP21()
    connection.fail_write_at = 3      # status, job 1, status, then job 2 breaks off
    batch = [(f"a-{n}", art(tmp_path, "a", (284, 96))) for n in (1, 2, 3)]
    with pytest.raises(LabelError) as error:
        printing.send("p21", (40, 14), batch, connect=lambda printer, device: connection,
                      directory=tmp_path, now=connection.clock)
    details = error.value.details
    assert (details["transmitted"], details["uncertain"], details["not_sent"]) == (["a-1"], ["a-2"], ["a-3"])
    assert len([data for data in connection.written if data != protocol.P21_STATUS]) == 1


def test_unreachable_printer_is_recorded(tmp_path):
    def refuse(printer, device):
        raise protocol.printer_error("printer_unreachable", "off")
    with pytest.raises(LabelError) as error:
        printing.send("pm220", (50, 30), [("one-1", art(tmp_path, "one"))], connect=refuse, directory=tmp_path)
    assert error.value.details["not_sent"] == ["one-1"]
    assert not jobs.lock_held("pm220", tmp_path)


def test_blank_artwork_is_refused_before_connecting(tmp_path):
    blank = tmp_path / "blank.png"
    Image.new("L", (800, 480), 255).save(blank)
    with pytest.raises(LabelError) as error:
        printing.send("pm220", (50, 30), [("b-1", blank)], connect=lambda *a: pytest.fail("connected"), directory=tmp_path)
    assert error.value.code == "blank_label"
    assert jobs.history(directory=tmp_path) == []


def test_a_job_that_died_is_reported_as_interrupted(tmp_path):
    journal = jobs.Journal("pm220", [{"id": "one-1"}, {"id": "two-2"}, {"id": "three-3"}], tmp_path)
    journal.mark(0, "transmitted")
    journal.mark(1, "sending")
    record = jobs.history(directory=tmp_path)[0]          # nobody holds the lock: the process is gone
    assert record["state"] == "interrupted"
    assert [label["state"] for label in record["labels"]] == ["transmitted", "uncertain", "not_sent"]
    with jobs.JobLock("pm220", tmp_path):
        assert jobs.history(directory=tmp_path)[0]["state"] == "running"


def test_selftest_is_sent_once(tmp_path):
    connection = FakeP21(framed(0, 12))      # ready, roll without a size tag
    record = printing.selftest(connect=lambda printer, device: connection, directory=tmp_path)
    assert connection.written == [protocol.P21_STATUS, b"SELFTEST\r\n"]
    assert record["labels"][0]["state"] == "transmitted"


# ---------------------------------------------------------------- command line

@pytest.fixture
def printer(monkeypatch, tmp_path):
    """Route the command line to fake printers and a private settings folder."""
    from nelko_agentlabel import bluetooth
    made = {}

    def connect(name, device):
        made[name] = FakePM220() if name == "pm220" else FakeP21()
        return made[name]

    monkeypatch.setenv("NELKO_AGENTLABEL_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(bluetooth, "connect", connect)
    monkeypatch.setattr(printing.time, "monotonic", Clock())      # frozen: the fakes advance their own clocks
    return made


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, json.loads(out.out), out.err


def test_print_command_sends_a_batch(printer, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(printing.time, "monotonic", lambda: next(TICKS))
    code, result, err = run(capsys, "print", "text-pm220", "text=M3 SCREWS", "--copies", "2", "--dir", str(tmp_path), "--json")
    assert code == 0 and result["ok"]
    assert [label["state"] for label in result["job"]["labels"]] == ["transmitted", "transmitted"]
    assert err.count("transmitted-id: ") == 2
    assert sum(event.startswith("job") for event in printer["pm220"].events) == 2
    assert "not printed" in result["note"]
    code, result, _ = run(capsys, "jobs", "--last", "--json")
    assert result["job"]["id"] and result["summary"] == {"transmitted": result["job"] and [l["id"] for l in result["job"]["labels"]]}


def test_reprint_sends_the_saved_artwork_unchanged(printer, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(printing.time, "monotonic", lambda: next(TICKS))
    code, rendered, _ = run(capsys, "render", "text-p21", "text=PLUG 2", "--dir", str(tmp_path), "--json")
    folder = rendered["labels"][0]["art"].rsplit("/", 1)[0]
    expected = printing.payload_for("p21", tmp_path / rendered["labels"][0]["art"], 40, 14)
    code, result, _ = run(capsys, "reprint", folder, "--dir", str(tmp_path), "--json")
    assert code == 0 and result["printer"] == "p21" and result["size"] == "40x14"
    assert expected in printer["p21"].written


def test_print_failure_is_reported_as_json(printer, tmp_path, capsys, monkeypatch):
    from nelko_agentlabel import bluetooth

    def refuse(name, device):
        raise protocol.printer_error("printer_unreachable", "off", "turn it on")
    monkeypatch.setattr(bluetooth, "connect", refuse)
    code, result, _ = run(capsys, "print", "text-p21", "text=HELLO", "--dir", str(tmp_path), "--json")
    assert code == EXIT_PRINTER and result["error"]["code"] == "printer_unreachable"
    assert result["error"]["not_sent"] == ["hello-1"] and result["error"]["job"]


def test_doctor_reports_printers(printer, tmp_path, capsys, monkeypatch):
    from nelko_agentlabel import bluetooth
    monkeypatch.setattr(bluetooth, "powered_on", lambda: True)
    monkeypatch.setattr(FakeP21, "read", lambda self, timeout, at_least=1: b"" if timeout < 0.1 else
                        (b"CONFIG \x00\xcb\x00\x00\x00\x01\x02\x03\x00\x00\r\n" if self.written[-1] == protocol.CONFIG else READY))
    code, result, _ = run(capsys, "doctor", "--dir", str(tmp_path), "--json")
    assert code == 0 and result["healthy"]
    by_name = {check["name"]: check for check in result["checks"]}
    assert by_name["printer p21"]["info"]["roll"] == "40x14" and by_name["printer pm220"]["ok"]
    assert not any(isinstance(data, bytes) and b"BITMAP" in data for data in printer["p21"].written)   # doctor never prints


def _ticks():
    value = 0.0
    while True:
        value += 0.3
        yield value


TICKS = _ticks()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Bluetooth bridge")
def test_macos_serial_callback_delivers_bytes():
    """Call the delegate the way IOBluetooth does, through the Objective-C runtime."""
    import ctypes
    import objc
    from nelko_agentlabel.bluetooth import p21_macos

    delegate = p21_macos._ChannelDelegate.alloc().init()
    runtime = ctypes.CDLL("/usr/lib/libobjc.dylib")
    runtime.sel_registerName.restype = ctypes.c_void_p
    runtime.sel_registerName.argtypes = [ctypes.c_char_p]
    runtime.objc_msgSend.restype = None
    runtime.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    selector = runtime.sel_registerName(b"rfcommChannelData:data:length:")
    runtime.objc_msgSend(objc.pyobjc_id(delegate), selector, None, READY + b"junk", 16)
    runtime.objc_msgSend(objc.pyobjc_id(delegate), selector, None, b"\x00\x01", 2)
    assert bytes(delegate.received) == READY + b"\x00\x01"


def test_density_reaches_both_printers_and_is_range_checked(tmp_path):
    from PIL import Image
    from nelko_agentlabel import printing, raster
    from nelko_agentlabel.errors import LabelError

    mono = Image.new("1", (400, 240), 255)
    mono.putpixel((200, 100), 0)
    assert b"SIZE 50.0 mm,30.0 mm\r\nDENSITY 15\r\nDIRECTION" in raster.pm220_payload(mono, 50, 30)
    assert b"SIZE 50.0 mm,30.0 mm\r\nDENSITY 8\r\nDIRECTION" in raster.pm220_payload(mono, 50, 30, 8)
    small = Image.new("1", (284, 96), 255)
    small.putpixel((100, 40), 0)
    assert b"DENSITY 15\r\nCLS" in raster.p21_payload(small, 40, 14)
    assert b"DENSITY 14\r\nCLS" in raster.p21_payload(small, 40, 14, 14)
    art = tmp_path / "art.png"
    small.convert("RGB").save(art)
    with pytest.raises(LabelError) as caught:
        printing.payload_for("p21", art, 40, 14, 16)
    assert caught.value.code == "bad_argument"


@pytest.mark.skipif(sys.platform != "darwin", reason="IOBluetooth is macOS only")
def test_mac_looks_for_an_unpaired_p21_before_giving_up(monkeypatch):
    from nelko_agentlabel.bluetooth import p21_macos
    from nelko_agentlabel.errors import LabelError

    class Device:
        def name(self):
            return "P21"

        def addressString(self):
            return "aa-bb-cc-11-22-33"

    class NoPaired:
        @staticmethod
        def pairedDevices():
            return []

    monkeypatch.setattr(p21_macos.IOBluetooth, "IOBluetoothDevice", NoPaired)
    one = Device()
    monkeypatch.setattr(p21_macos, "_scan", lambda seconds=8: [one])
    assert p21_macos._find(None) is one
    monkeypatch.setattr(p21_macos, "_scan", lambda seconds=8: [])
    with pytest.raises(LabelError) as caught:
        p21_macos._find(None)
    assert caught.value.code == "printer_not_found"
    monkeypatch.setattr(p21_macos, "_scan", lambda seconds=8: [one, Device()])
    with pytest.raises(LabelError) as caught:
        p21_macos._find(None)
    assert caught.value.code == "several_printers"
