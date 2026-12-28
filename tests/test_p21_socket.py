"""P21 transport for Windows and Linux, tested over an ordinary socket pair (no Bluetooth needed)."""
import socket
import threading

import pytest

from nelko_agentlabel import bluetooth, printing, protocol
from nelko_agentlabel.bluetooth import p21_socket
from nelko_agentlabel.errors import LabelError

ADDRESS = "AA:BB:CC:11:22:33"


def frame(first: int, length: int = 40, width: int = 14) -> bytes:
    body = bytes([first, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, length, 0x0F, width])
    crc = protocol.crc16(body)
    return body + bytes([crc >> 8, crc & 0xFF])


@pytest.fixture
def pair():
    ours, printer = socket.socketpair()
    connection = p21_socket.P21Socket(ADDRESS, opener=lambda address: ours)
    yield connection, printer
    connection.close()
    printer.close()


def test_addresses_are_normalised():
    assert p21_socket.normalise("aa-bb-cc-11-22-33") == ADDRESS
    assert p21_socket.normalise("aabbcc112233") == ADDRESS
    assert p21_socket.normalise(" AA:BB:CC:11:22:33 ") == ADDRESS
    assert p21_socket.normalise("/dev/rfcomm0") is None
    with pytest.raises(LabelError) as caught:
        p21_socket.P21Socket("printer", opener=lambda address: None)
    assert caught.value.code == "bad_device"


def test_bluetoothctl_output_lists_only_p21s():
    output = "Device AA:BB:CC:11:22:33 P21\nDevice AA:BB:CC:DD:EE:FF Keyboard K380\nDevice 11:22:33:44:55:66 P21_B2\nnoise\n"
    assert p21_socket.parse_bluetoothctl(output) == [{"name": "P21", "address": ADDRESS},
                                                     {"name": "P21_B2", "address": "11:22:33:44:55:66"}]


def test_windows_device_list_gives_addresses():
    one = '{"FriendlyName":"P21","InstanceId":"BTHENUM\\\\DEV_AABBCC112233\\\\8&2E1A&0&BLUETOOTHDEVICE_AABBCC112233"}'
    assert p21_socket.parse_windows_devices(one) == [{"name": "P21", "address": ADDRESS}]
    several = ('[{"FriendlyName":"Mouse","InstanceId":"BTHENUM\\\\DEV_AABBCCDDEEFF\\\\1"},'
               '{"FriendlyName":"P21","InstanceId":"BTHENUM\\\\DEV_AABBCC112233\\\\1"},'
               '{"FriendlyName":"P21","InstanceId":"BTHENUM\\\\{00001101}_LOCALMFG&0000\\\\7&1&0&AABBCC112233_C00000000"},'
               '{"FriendlyName":null,"InstanceId":null}]')
    assert p21_socket.parse_windows_devices(several) == [{"name": "P21", "address": ADDRESS}]
    assert p21_socket.parse_windows_devices("") == [] and p21_socket.parse_windows_devices("not json") == []


def test_one_paired_printer_is_used_without_an_address(monkeypatch):
    monkeypatch.setattr(p21_socket, "paired", lambda: [{"name": "P21", "address": ADDRESS, "paired": True}])
    ours, printer = socket.socketpair()
    connection = p21_socket.P21Socket(opener=lambda address: ours)
    assert connection.address == ADDRESS
    connection.close()
    printer.close()


@pytest.mark.parametrize("system, found, code", [("win32", [], "printer_not_paired"), ("linux", [], "printer_not_found"),
                                                 ("linux", None, "device_needed"),
                                                 ("linux", [{"address": "A"}, {"address": "B"}], "several_printers")])
def test_missing_or_ambiguous_printers_are_explained(monkeypatch, system, found, code):
    monkeypatch.setattr(p21_socket.sys, "platform", system)
    monkeypatch.setattr(p21_socket, "paired", lambda: found)
    monkeypatch.setattr(p21_socket, "discover", lambda: [])
    with pytest.raises(LabelError) as caught:
        p21_socket.P21Socket(opener=lambda address: None)
    assert caught.value.code == code and caught.value.hint


def test_a_refused_connection_is_printer_unreachable():
    def refuse(address):
        raise ConnectionRefusedError(111, "Connection refused")

    with pytest.raises(LabelError) as caught:
        p21_socket.P21Socket(ADDRESS, opener=refuse)
    assert caught.value.code == "printer_unreachable" and caught.value.exit_code == 4


def test_status_query_round_trip(pair):
    connection, printer = pair

    def answer():
        assert printer.recv(64) == protocol.P21_STATUS
        printer.sendall(frame(0)[:5])          # a reply may arrive in pieces
        printer.sendall(frame(0)[5:])

    worker = threading.Thread(target=answer)
    worker.start()
    status = protocol.p21_status(connection)
    worker.join()
    assert status[0] == 0 and protocol.p21_roll(status) == (40, 14)


def test_read_returns_nothing_after_the_timeout(pair):
    connection, _ = pair
    assert connection.read(0.05) == b""


def test_large_writes_arrive_whole_and_in_order(pair):
    connection, printer = pair
    data = bytes(range(256)) * 20
    received = bytearray()

    def drain():
        while len(received) < len(data):
            received.extend(printer.recv(4096))

    worker = threading.Thread(target=drain)
    worker.start()
    connection.write(data)
    worker.join()
    assert bytes(received) == data


def test_a_printer_that_goes_away_stops_the_transfer(pair):
    connection, printer = pair
    printer.close()
    assert connection.read(0.2) == b""            # the far end is gone
    with pytest.raises(LabelError) as caught:
        connection.write(b"SIZE")
    assert caught.value.code == "printer_disconnected" and caught.value.details["sent_bytes"] == 0


def test_a_whole_label_goes_out_through_the_socket_transport(tmp_path, monkeypatch):
    from PIL import Image

    art = tmp_path / "p21-art.png"
    image = Image.new("RGB", (284, 96), "white")
    image.paste("black", (20, 20, 120, 70))
    image.save(art)
    ours, printer = socket.socketpair()
    seen = bytearray()

    def machine():
        while True:
            piece = printer.recv(4096)
            if not piece:
                return
            seen.extend(piece)
            if piece.endswith(protocol.P21_STATUS):
                printer.sendall(frame(0))

    worker = threading.Thread(target=machine, daemon=True)
    worker.start()
    monkeypatch.setattr(bluetooth, "connect", lambda name, device=None: p21_socket.P21Socket(ADDRESS, opener=lambda a: ours))
    record = printing.send("p21", (40, 14), [("label-1", art)], directory=tmp_path)
    printer.close()
    assert record["state"] == "transmitted" and [label["state"] for label in record["labels"]] == ["transmitted"]
    assert b"SIZE 14.0 mm,40.0 mm" in seen and seen.rstrip().endswith(b"PRINT 1")


def test_linux_socket_address_layout():
    packed = p21_socket.sockaddr_rc(ADDRESS, 1)
    assert packed == bytes([31, 0, 0x33, 0x22, 0x11, 0xCC, 0xBB, 0xAA, 1, 0]) or \
        packed == bytes([0, 31, 0x33, 0x22, 0x11, 0xCC, 0xBB, 0xAA, 1, 0])   # big-endian machines
    assert len(packed) == 10


def test_an_unpaired_printer_is_found_by_scanning_on_linux(monkeypatch):
    monkeypatch.setattr(p21_socket.sys, "platform", "linux")
    monkeypatch.setattr(p21_socket, "paired", lambda: [])
    monkeypatch.setattr(p21_socket, "discover", lambda: [{"name": "P21", "address": ADDRESS, "paired": False}])
    ours, printer = socket.socketpair()
    connection = p21_socket.P21Socket(opener=lambda address: ours)
    assert connection.address == ADDRESS
    connection.close()
    printer.close()
