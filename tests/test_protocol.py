"""Protocol tests against a simulated exchange.  Run:  python3 -m pytest tests"""

from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import sys

import pytest

def _find(*parts: str) -> Path:
    """custom_components/... in this folder or any parent (e.g. /config)."""
    here = Path(__file__).resolve()
    for folder in (here.parent, *here.parents):
        candidate = folder.joinpath("custom_components", *parts)
        if candidate.exists():
            return candidate
    raise SystemExit("custom_components/" + "/".join(parts) + " not found")


_spec = importlib.util.spec_from_file_location("mline_protocol", _find("mline", "protocol.py"))
proto = importlib.util.module_from_spec(_spec)
sys.modules["mline_protocol"] = proto
_spec.loader.exec_module(proto)


class FakeExchange:
    """Minimal model of the exchange side of the protocol (serial-like API)."""

    def __init__(self, drop_every: int = 0) -> None:
        self.mem = bytearray(0x10000)
        self.out = bytearray()
        self.state = "idle"
        self.addr = 0
        self.log: list[str] = []
        self.drop_every = drop_every
        self.busy_after_apply = 0  # bytes ignored after "apply configuration"
        self._busy = 0
        self._n = 0

    # serial API
    def write(self, data: bytes) -> None:
        for b in data:
            self._n += 1
            if self._busy:
                self._busy -= 1
                continue  # storing settings, deaf
            if self.drop_every and self._n % self.drop_every == 0:
                continue  # byte lost on the line
            self._rx(b)

    def read(self, n: int) -> bytes:
        data, self.out = bytes(self.out[:n]), self.out[n:]
        return data

    def reset_input_buffer(self) -> None:
        self.out.clear()

    def close(self) -> None:
        pass

    # exchange logic
    def _echo(self, b: int) -> None:
        self.out.append(b)

    def _rx(self, b: int) -> None:
        c = chr(b)
        st = self.state
        if st == "idle":
            if c in "ST":
                self._echo(b)
                if c == "T" and self.log[-1:] == ["S"]:
                    self.state = "cmd"
                self.log.append(c)
        elif st == "cmd":
            if c == "A":
                self._echo(b)
                self.state = "lo"
            elif c == "R":
                self.out.append(self.mem[self.addr])
                self.addr += 1
            elif c == "W":
                self._echo(b)
                self.state = "data"
            elif c == "E":
                self._echo(b)
                self.state = "endcmd"
            elif c in "ST":
                self._echo(b)
        elif st == "lo":
            self._echo(b)
            self.addr = b
            self.state = "hi"
        elif st == "hi":
            self._echo(b)
            self.addr |= b << 8
            self.state = "cmd"
        elif st == "data":
            self._echo(b)
            self.mem[self.addr] = b
            self.addr += 1
            self.state = "cmd"
        elif st == "endcmd":
            self.log.append(f"end:{c}")
            self.state = "idle"
            if c == "E" and self.busy_after_apply:
                self._busy = self.busy_after_apply  # like the real M-LINE: no echo
                return
            self._echo(b)


def _client(fake: FakeExchange) -> proto.MLineClient:
    return proto.MLineClient("fake", timeout=0, serial_factory=lambda: fake)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(proto.time, "sleep", lambda s: None)


def test_read_write_roundtrip():
    fake = FakeExchange()
    fake.mem[0x81EF] = 0x52
    fake.mem[0x8100:0x8140] = bytes(range(64))
    client = _client(fake)
    with client.session() as pbx:
        assert pbx.read_version() == 0x52
        assert pbx.read(0x8100, 64) == bytes(range(64))
        pbx.write(0x8200, b"\x01\x02\x03")
    assert fake.mem[0x8200:0x8203] == b"\x01\x02\x03"
    assert fake.log[-1] == "end:X"


def test_lossy_line_recovers():
    fake = FakeExchange(drop_every=23)
    fake.mem[0x8000:0x8100] = bytes(range(256))
    client = _client(fake)
    with client.session() as pbx:
        assert pbx.read(0x8000, 256) == bytes(range(256))


def test_status_decoding():
    fake = FakeExchange()
    fake.mem[0x37:0x39] = bytes((0b11111110, 0b11111011))  # 21 and 33 off hook
    fake.mem[0x09:0x0B] = bytes((0b00000110, 0))  # 22 and 23 ring
    fake.mem[0x23:0x27] = bytes((0x40, 0x30, 0x00, 0x00))  # 91 busy, 92 ringing
    fake.mem[0x31:0x33] = bytes((0, 0x80))  # trunk 92 rings line 38
    with _client(fake).session() as pbx:
        raw = pbx.read_status()
    assert raw.off_hook == {21, 33}
    assert proto.extensions_in(raw.ring_mask) == {22, 23}
    assert raw.trunk_seized(0) and not raw.trunk_ringing(0)
    assert raw.trunk_ringing(1) and not raw.trunk_seized(1)
    assert proto.extensions_in(raw.trunk_ring_mask(1)) == {38}


def test_call_log_wraparound():
    fake = FakeExchange()
    rec = bytes.fromhex("21 91 25 22 18 ff ff 00 00 00 06 23 54 23 06 95".replace(" ", ""))
    last = proto.CALLLOG_END - 16
    fake.mem[last : last + 16] = rec
    fake.mem[proto.CALLLOG_BEGIN : proto.CALLLOG_BEGIN + 16] = rec
    write_ptr = proto.CALLLOG_BEGIN + 16
    fake.mem[0x8000:0x8008] = bytes(
        (write_ptr & 0xFF, write_ptr >> 8, 0, 0, last & 0xFF, last >> 8, 0, 0)
    )
    with _client(fake).session() as pbx:
        oldest, wp = pbx.read_calllog_pointers()
        assert (oldest, wp) == (last, write_ptr)
        assert proto.calllog_count(oldest, wp) == 2
        records, ptr = pbx.read_call_records(oldest, wp)
    assert ptr == write_ptr
    assert len(records) == 2
    r = records[0]
    assert (r.extension, r.trunk, r.number) == ("21", "91", "252218")
    assert (r.pulses, r.duration) == (0, 6)
    assert r.start == datetime(1995, 6, 23, 23, 54)


def test_set_clock():
    fake = FakeExchange()
    client = _client(fake)
    client.set_clock(datetime(2026, 9, 29, 8, 7, 5))
    assert fake.mem[0x80D0:0x80D6] == bytes((0x08, 0x07, 0x05, 0x29, 0x09, 0x26))
    assert fake.log[-1] == "end:D"


def test_redirect_codes():
    # TSET display: 0x80 | (code-53)<<4 | 8 if 31..38 | line index
    assert proto.encode_redirect(53, 23) == 0x82
    assert proto.encode_redirect(56, 35) == 0xBC
    for code in (53, 54, 55, 56):
        for target in proto.EXTENSIONS:
            assert proto.decode_redirect(proto.encode_redirect(code, target)) == (code, target)
    assert proto.decode_redirect(0) is None
    assert proto.encode_redirect(None) == 0


def test_callback_codes():
    assert proto.decode_callback(0x82) == 23
    assert proto.decode_callback(0x8C) == 35
    assert proto.decode_callback(0xC9) == 92
    assert proto.decode_callback(0) is None


def test_services_roundtrip():
    fake = FakeExchange()
    fake.mem[0x8080:0x80C0] = b"\xff" * 64
    client = _client(fake)
    client.set_redirect(23, 54, 31)
    client.set_alarm(23, False, (6, 30))
    client.set_alarm(35, True, (22, 5))
    client.set_access(23, 92, True)
    client.set_access(38, 92, True)
    client.set_access(23, 92, False)
    fake.mem[0x8060 + 9] = 0x81  # line 32 waits for a call-back from 22
    fake.mem[0x8008:0x800A] = b"\xff\xff"  # general access on 91
    fake.mem[0x857A] = 0xFF
    fake.mem[0x80E8] = 0x10  # one parked call
    with client.session() as pbx:
        svc = pbx.read_services()
    assert svc.redirect(23) == (54, 31) and svc.redirect(24) is None
    assert fake.mem[0x8050 + 2] == 0x98
    assert svc.alarm(23, False) == (6, 30) and svc.alarm(23, True) is None
    assert fake.mem[0x8080 + 4 : 0x8080 + 6] == b"\x06\x30"
    assert svc.alarm(35, True) == (22, 5)
    assert fake.mem[0x80A0 + 2 * 12 : 0x80A0 + 2 * 12 + 2] == b"\x22\x05"
    assert not svc.access(23, 92) and svc.access(38, 92)
    assert fake.mem[0x80C2:0x80C4] == b"\x00\x80"
    assert svc.callback(32) == 22
    assert svc.general(91) and not svc.general(92)
    assert svc.redirect_locked and svc.parked == 1
    client.set_alarm(23, False, None)
    client.cancel_all("redirects")
    client.cancel_general()
    client.clear_parking()
    with client.session() as pbx:
        svc = pbx.read_services()
    assert svc.alarm(23, False) is None and svc.redirect(23) is None
    assert not svc.general(91) and svc.parked == 0
    assert fake.log[-1] == "end:X"


def test_restore_after_power_loss():
    fake = FakeExchange()
    fake.mem[0x8080:0x80C0] = b"\xff" * 64  # wiped exchange: no alarms, nothing else
    snapshot = {
        "redirect": bytes([0, proto.encode_redirect(53, 23)]) + bytes(14),
        "alarm_once": b"\xff" * 32,
        "alarm_daily": b"\xff\xff\x06\x30" + b"\xff" * 28,
        "access": bytes((0x07, 0x00)) + bytes(6),  # 21..23 ring for trunk 91
    }
    client = _client(fake)
    client.restore_services(snapshot, datetime(2026, 10, 1, 9, 30, 0))
    assert fake.mem[0x80D0:0x80D6] == bytes((0x09, 0x30, 0x00, 0x01, 0x10, 0x26))
    with client.session() as pbx:
        svc = pbx.read_services()
    assert svc.redirect(22) == (53, 23)
    assert svc.alarm(22, True) == (6, 30) and svc.alarm(21, True) is None
    assert svc.access(21, 91) and svc.access(23, 91) and not svc.access(24, 91)


FACTORY = {
    "in_mask": b"\xff" * 8,
    "perm": b"\xbf" + b"\x3f" * 15,
    "night": bytes(3),
    "ring": bytes((1, 0, 2, 0, 0, 1, 0, 2)) * 2,
    "lp": b"\xff",
    "g1": b"\x0f",
    "g2": b"\x00",
    "g3": b"\x80\x00",
    "g4": bytes(2),
    "g5": b"\x07",
    "g6j": bytes(range(1, 11)) + bytes(6),
    "g6l": bytes(10) + bytes(range(1, 7)),
    "g7": b"\x01" * 4,
    "g8": bytes(2),
    "g9": b"\x00",
    "gp": bytes(2),
    "g0": b"\x41",
    "timers": bytes((0x0A, 0x0F, 0x1E, 0x3C, 0x3C, 0x1E, 0x96, 0x19, 0xC8)),
    "day_night": bytes((0x07, 0x00, 0x18, 0x30)),
}


def test_config_fields_match_factory_settings():
    """TSET's factory values must decode to the tables printed in the manual."""
    raw = FACTORY
    e21, e22, e28, e31 = (proto.extension_fields(e) for e in (21, 22, 28, 31))
    assert e21["privileged"].get(raw) and not e22["privileged"].get(raw)
    assert e21["call_class"].get(raw) == "international" and not e21["service7"].get(raw)
    assert all(e22[f"{d}_{t}"].get(raw) for d in ("in", "out") for t in proto.TRUNKS)
    assert e21["ring_day_91"].get(raw) and not e21["ring_day_92"].get(raw)
    assert e22["ring_night_92"].get(raw) and e31["ring_day_93"].get(raw)
    assert e28["no_notify"].get(raw) and not e21["no_notify"].get(raw)
    assert e21["door1"].get(raw) == "J1" and proto.extension_fields(32)["door1"].get(raw) == "J0"
    assert proto.extension_fields(33)["door2"].get(raw) == "L1" and e21["door2"].get(raw) == "off"
    t91 = proto.trunk_fields(91)
    assert t91["call_log"].get(raw) == "always" and t91["general_access_allowed"].get(raw)
    assert not t91["dtmf"].get(raw) and t91["dial_in"].get(raw) == "off"
    g = proto.global_fields()
    assert g["fax_line"].get(raw) == "28" and g["switch_mode_3"].get(raw) == "M1"
    assert [d for d in proto.WEEKDAYS if g[f"night_{d}"].get(raw)] == ["sun", "sat"]
    timers = [g[f"timer_{name}"].get(raw) for name, _, _ in proto.TIMERS]
    assert timers == [2.0, 15, 30, 60, 60, 30, 30, 5, 0.1]
    assert proto.decode_day_night(raw["day_night"]) == ((7, 0), (18, 30))


def test_config_write_applies_with_e():
    fake = FakeExchange()
    for key, (address, length) in proto.CONFIG_REGIONS.items():
        fake.mem[address : address + length] = FACTORY[key]
    client = _client(fake)
    fields = proto.extension_fields(23)
    client.modify_config("perm", lambda old: fields["call_class"].apply(old, "regional"))
    client.modify_config("ring", lambda old: fields["ring_night_91"].apply(old, True))
    client.modify_config("lp", lambda old: proto.trunk_fields(92)["call_log"].apply(old, "pulses"))
    timer = proto.global_fields()["timer_door_open"]
    client.modify_config("timers", lambda old: timer.apply(old, 8))
    client.set_day_night(True, (22, 15))
    assert fake.log[-1] == "end:E"
    assert fake.mem[0x81C0 + 2] == 0x1F  # only bits 4-5 of line 23 changed
    assert fake.mem[0x81D8] == 0x05  # 21 and 23 ring at night for trunk 91
    assert fake.mem[0x81E8] == 0xFD  # trunk 92: log only with pulses
    assert fake.mem[0x8187 + 7] == 40
    assert fake.mem[0x80D8:0x80DC] == bytes((0x07, 0x00, 0x22, 0x15))
    with client.session() as pbx:
        raw = pbx.read_config()
    assert fields["call_class"].get(raw) == "regional"
    assert proto.trunk_fields(92)["call_log"].get(raw) == "pulses"
    assert proto.trunk_fields(91)["call_log"].get(raw) == "always"


def test_apply_waits_for_silent_exchange():
    """Real M-LINE: no echo of the apply command, then deaf for a while."""
    fake = FakeExchange()
    fake.busy_after_apply = 25
    client = _client(fake)
    client.modify_config("lp", lambda old: b"\xf1")
    assert fake.mem[0x81E8] == 0xF1
    assert fake.log[-1] == "end:X"  # it answered a handshake again
    with client.session() as pbx:
        assert pbx.read(0x81E8, 1) == b"\xf1"


def _fake_serial_module(monkeypatch, calls):
    import types

    mod = types.ModuleType("serial")
    mod.EIGHTBITS, mod.PARITY_NONE, mod.STOPBITS_ONE = 8, "N", 1

    class Local:
        def __init__(self, **kw):
            calls.append(("Serial", kw))

    mod.Serial = Local
    mod.serial_for_url = lambda url, **kw: calls.append(("url", url, kw)) or object()
    monkeypatch.setitem(sys.modules, "serial", mod)


def test_network_converter_url(monkeypatch):
    calls = []
    _fake_serial_module(monkeypatch, calls)
    proto.MLineClient("socket://192.168.1.254:10001")._open_serial()
    kind, url, kw = calls[0]
    assert (kind, url, kw["baudrate"]) == ("url", "socket://192.168.1.254:10001", 2400)
    assert "exclusive" not in kw
    calls.clear()
    proto.MLineClient("/dev/ttyUSB0")._open_serial()
    assert calls[0][0] == "Serial" and calls[0][1]["exclusive"] is True


def test_calllog_previous_wraps():
    begin, end = proto.CALLLOG_BEGIN, proto.CALLLOG_END
    assert proto.calllog_previous(begin + 32) == begin + 16
    assert proto.calllog_previous(begin) == end - 16
