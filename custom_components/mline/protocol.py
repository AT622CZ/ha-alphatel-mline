"""Serial protocol of the Alphatel M-LINE / T-LINE PBX.

Reverse engineered from TSET.EXE v2 (Turbo Pascal 6, 2008).  This module has
no Home Assistant dependency so it can also be used from the command line
(see ``mline_cli.py``).

Line settings: 2400 Bd, 8 data bits, no parity, 1 stop bit (INT 14h AL=0xA3).

Every byte sent by the PC is echoed back by the exchange, except for the
``R`` (read) command which is answered by one data byte.

    Session start   PC 'S' -> 'S',  PC 'T' -> 'T'
    Set address     PC 'A' -> 'A',  PC <lo> -> <lo>,  PC <hi> -> <hi>
    Read byte       PC 'R' -> <data>          (address auto-increments)
    Write byte      PC 'W' -> 'W',  PC <data> -> <data>   ('?' = rejected)
    Session end     PC 'E' -> 'E',  PC <cmd> -> <cmd>     ('!' = rejected)
                    cmd 'X' = just exit, 'E' = apply configuration,
                    'D' = apply date/time

Addresses below 0x0080 are the internal RAM of the exchange CPU (live
state), 0x8000 and up is the battery backed RAM (configuration, call log).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import threading
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

BAUDRATE = 2400

_S = ord("S")
_T = ord("T")
_A = ord("A")
_R = ord("R")
_W = ord("W")
_E = ord("E")
_REJECT_WRITE = ord("?")
_REJECT_END = ord("!")

END_EXIT = ord("X")
END_APPLY_CONFIG = ord("E")
END_APPLY_CLOCK = ord("D")
APPLY_COMMANDS = (END_APPLY_CONFIG, END_APPLY_CLOCK)
# How long the exchange may stay silent while it stores applied settings.
APPLY_WAIT = 40.0

# TSET reads in blocks of 32 bytes, re-sending the address for every block.
READ_BLOCK = 32

# --- memory map (from the region table in TSET's data segment) -------------

ADDR_CALLLOG_HEADER = 0x8000  # 8 bytes: [0:2] write ptr, [4:6] oldest record
ADDR_CLOCK = 0x80D0  # 6 bytes BCD: hh mm ss DD MM YY
ADDR_DAY_NIGHT = 0x80D8  # 4 bytes BCD: day hh mm, night hh mm
ADDR_DAY_NIGHT_REGION = (ADDR_DAY_NIGHT, 4)
ADDR_VERSION = 0x81EF  # 1 byte firmware version

CALLLOG_BEGIN = 0x8580  # ring buffer of 16 byte records up to 0xFFFF
CALLLOG_END = 0x10000
CALL_RECORD_SIZE = 16
CALLLOG_CAPACITY = (CALLLOG_END - CALLLOG_BEGIN) // CALL_RECORD_SIZE

# Internal RAM, polled by TSET "Ústředna / Sleduj".
RAM_RING_A = (0x09, 2)  # 16 bit mask of ringing extensions
RAM_TRUNK_STATE = (0x23, 4)  # one state byte per trunk 91..94
RAM_TRUNK_RING = (0x2F, 8)  # per trunk 16 bit mask of extensions it rings
RAM_HOOK = (0x37, 2)  # 16 bit mask, bit = 1 -> handset on hook
RAM_RING_B = (0x3D, 2)  # 16 bit mask of ringing extensions

EXTENSIONS: tuple[int, ...] = (*range(21, 29), *range(31, 39))
TRUNKS: tuple[int, ...] = (91, 92, 93, 94)
EXT_BIT = {ext: bit for bit, ext in enumerate(EXTENSIONS)}

TRUNK_SEIZED = 0x40
TRUNK_RING_THRESHOLD = 0x28

# Services (TSET "Služby"), the same the users set with their phones.
# Per-extension bytes use the extension index 0..15 (21..28, 31..38).
SVC_GENERAL = (0x8008, 8)  # per trunk 2 bytes, both non-zero = general access
SVC_REDIRECT = (0x8050, 16)  # 1 byte per extension, see decode_redirect
SVC_CALLBACK = (0x8060, 16)  # 1 byte per extension, see decode_callback
SVC_ALARM_ONCE = (0x8080, 32)  # 2 bytes per extension: hh mm BCD, FF = off
SVC_ALARM_DAILY = (0x80A0, 32)
SVC_ACCESS = (0x80C0, 8)  # per trunk a 16 bit mask of extensions it rings
SVC_PARK_TRUNK = (0x80E8, 6)  # parking places 1..6
SVC_PARK_EXT = (0x80F3, 6)
SVC_REDIRECT_LOCK = (0x857A, 1)  # FF = changing redirects is blocked (73 2)
SERVICE_REGIONS = {
    "general": SVC_GENERAL,
    "redirect": SVC_REDIRECT,
    "callback": SVC_CALLBACK,
    "alarm_once": SVC_ALARM_ONCE,
    "alarm_daily": SVC_ALARM_DAILY,
    "access": SVC_ACCESS,
    "park_trunk": SVC_PARK_TRUNK,
    "park_ext": SVC_PARK_EXT,
    "redirect_lock": SVC_REDIRECT_LOCK,
}

# Configuration (TSET "Nastavení"); written with the 'E' end command.
CONFIG_REGIONS = {
    "in_mask": (0x81E0, 8),  # per trunk: 16 bit mask of extensions allowed "In"
    "perm": (0x81C0, 16),  # per extension: b0-3 "Out" 91..94, b4-5 class, b6 "7", b7 "7n"
    "night": (0x81A7, 3),  # [0] permission byte of night line "00", [1:3] mask "00"
    "ring": (0x81D0, 16),  # day: 4 trunks x 16 bit mask, then night
    "lp": (0x81E8, 1),  # call log: bit t = always, bit 4+t = log (with 16 kHz pulses)
    "g1": (0x81EC, 1),  # bit t: general access / call pick-up allowed
    "g2": (0x81A6, 1),  # direct dial-in: bit t = day, bit 4+t = night
    "g3": (0x81EA, 2),  # extension masks ...
    "g4": (0x81ED, 2),
    "g5": (0x81E9, 1),  # fax line: extension index, FF = off
    "g6j": (0x81B0, 16),  # door phone button per extension, 0 = none, 1..10
    "g6l": (0x8190, 16),
    "g7": (0x81AA, 4),  # mode 0..9 of universal switches 1..4
    "g8": (0x81AE, 2),
    "g9": (0x81A5, 1),  # bit t: trunk uses DTMF dialling
    "gp": (0x81A2, 2),
    "g0": (0x81A4, 1),  # night mode on weekdays, bit 0 = Sunday
    "timers": (0x8187, 9),
    "day_night": ADDR_DAY_NIGHT_REGION,  # BCD: day hh mm, night hh mm
}

CALL_CLASSES = {"local": 0x00, "regional": 0x10, "national": 0x20, "international": 0x30}
LP_MODES = ("off", "pulses", "always")
DIAL_IN_MODES = ("off", "day", "night", "both")
WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
# (name, byte in "timers", raw units per second)
TIMERS = (
    ("trunk_dial_delay", 8, 100),
    ("redirect_delay", 1, 1),
    ("ring_after_transfer", 2, 1),
    ("ring_on_return", 3, 1),
    ("wait_for_transfer", 4, 1),
    ("ring_after_dial_in", 5, 1),
    ("ring_after_failed_dial_in", 6, 5),
    ("door_open", 7, 5),
    ("trunk_flash", 0, 100),
)


@dataclass(frozen=True)
class BitField:
    """One flag inside a configuration region."""

    key: str
    offset: int
    mask: int

    def get(self, raw: dict[str, bytes]) -> bool:
        return bool(raw[self.key][self.offset] & self.mask)

    def apply(self, old: bytes, value: bool) -> bytes:
        new = bytearray(old)
        if value:
            new[self.offset] |= self.mask
        else:
            new[self.offset] &= ~self.mask & 0xFF
        return bytes(new)


@dataclass(frozen=True)
class ChoiceField:
    """A few bits (or a whole byte) with named values."""

    key: str
    offset: int
    mask: int
    values: tuple[tuple[str, int], ...]  # (option, masked value)

    @property
    def options(self) -> list[str]:
        return [name for name, _ in self.values]

    def get(self, raw: dict[str, bytes]) -> str | None:
        current = raw[self.key][self.offset] & self.mask
        for name, value in self.values:
            if value == current:
                return name
        return None

    def apply(self, old: bytes, option: str) -> bytes:
        value = dict(self.values)[option]
        new = bytearray(old)
        new[self.offset] = new[self.offset] & ~self.mask & 0xFF | value
        return bytes(new)


@dataclass(frozen=True)
class NumberField:
    """A duration stored as ``seconds * per_second`` in one byte."""

    key: str
    offset: int
    per_second: int

    @property
    def maximum(self) -> float:
        return 255 / self.per_second

    @property
    def step(self) -> float:
        return 1 / self.per_second

    def get(self, raw: dict[str, bytes]) -> float:
        return raw[self.key][self.offset] / self.per_second

    def apply(self, old: bytes, seconds: float) -> bytes:
        value = round(seconds * self.per_second)
        if not 0 <= value <= 255:
            raise ValueError("value out of range")
        new = bytearray(old)
        new[self.offset] = value
        return bytes(new)


def _ext_bit(key: str, base: int, ext: int) -> BitField:
    index = ext_index(ext)
    return BitField(key, base + index // 8, 1 << (index % 8))


def _permission_fields(key: str, offset: int) -> dict[str, BitField | ChoiceField]:
    """Fields of one permission byte (an extension, or the night line "00")."""
    fields: dict[str, BitField | ChoiceField] = {
        f"out_{trunk}": BitField(key, offset, 1 << t) for t, trunk in enumerate(TRUNKS)
    }
    fields["call_class"] = ChoiceField(key, offset, 0x30, tuple(CALL_CLASSES.items()))
    fields["service7"] = BitField(key, offset, 0x40)
    fields["privileged"] = BitField(key, offset, 0x80)
    return fields


def extension_fields(ext: int) -> dict[str, BitField | ChoiceField]:
    """Configuration of one extension (TSET screens 1-3)."""
    index = ext_index(ext)
    door = lambda letter: tuple(  # noqa: E731
        [("off", 0)] + [(f"{letter}{n % 10}", n) for n in range(1, 11)]
    )
    fields = _permission_fields("perm", index)
    for t, trunk in enumerate(TRUNKS):
        fields[f"in_{trunk}"] = _ext_bit("in_mask", 2 * t, ext)
        fields[f"ring_day_{trunk}"] = _ext_bit("ring", 2 * t, ext)
        fields[f"ring_night_{trunk}"] = _ext_bit("ring", 8 + 2 * t, ext)
    fields["night_by_00"] = _ext_bit("night", 1, ext)
    fields["no_notify"] = _ext_bit("g3", 0, ext)
    fields["direct_trunk"] = _ext_bit("g4", 0, ext)
    fields["switch_m8"] = _ext_bit("g8", 0, ext)
    fields["flash"] = _ext_bit("gp", 0, ext)
    fields["door1"] = ChoiceField("g6j", index, 0xFF, door("J"))
    fields["door2"] = ChoiceField("g6l", index, 0xFF, door("L"))
    return fields


def night_line_fields() -> dict[str, BitField | ChoiceField]:
    """Permissions of the virtual line "00" used in night mode."""
    return _permission_fields("night", 0)


def trunk_fields(trunk: int) -> dict[str, BitField | ChoiceField]:
    t = trunk_index(trunk)
    low, high = 1 << t, 0x10 << t
    return {
        "call_log": ChoiceField(
            "lp", 0, low | high, (("off", 0), ("pulses", high), ("always", low | high))
        ),
        "general_access_allowed": BitField("g1", 0, low),
        "dtmf": BitField("g9", 0, low),
        "dial_in": ChoiceField(
            "g2", 0, low | high,
            (("off", 0), ("day", low), ("night", high), ("both", low | high)),
        ),  # fmt: skip
    }


def global_fields() -> dict[str, BitField | ChoiceField | NumberField]:
    fields: dict[str, BitField | ChoiceField | NumberField] = {
        "fax_line": ChoiceField(
            "g5", 0, 0xFF, (("off", 0xFF), *((str(e), i) for i, e in enumerate(EXTENSIONS)))
        )
    }
    for n in range(4):
        fields[f"switch_mode_{n + 1}"] = ChoiceField(
            "g7", n, 0xFF, tuple((f"M{m}", m) for m in range(10))
        )
    for d, day in enumerate(WEEKDAYS):
        fields[f"night_{day}"] = BitField("g0", 0, 1 << d)
    for name, offset, per_second in TIMERS:
        fields[f"timer_{name}"] = NumberField("timers", offset, per_second)
    return fields


def decode_day_night(data: bytes) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """(day start, night start) as (hour, minute)."""
    return decode_alarm(data[0:2]), decode_alarm(data[2:4])


# What is written back after the exchange lost its memory (dead backup battery).
RESTORED_SERVICES = ("redirect", "alarm_once", "alarm_daily", "access")

# Phone codes 53..56
REDIRECT_MODES = {53: "always", 54: "busy", 55: "no_answer", 56: "busy_no_answer"}
ALARM_OFF = b"\xff\xff"


class MLineError(Exception):
    """Communication with the exchange failed."""


class MLineTimeout(MLineError):
    """The exchange did not answer."""


class MLineRejected(MLineError):
    """The exchange refused an operation."""


# --- helpers ---------------------------------------------------------------


def bcd(value: int) -> int:
    """Decode one packed BCD byte."""
    return (value >> 4) * 10 + (value & 0x0F)


def to_bcd(value: int) -> int:
    """Encode 0..99 as packed BCD."""
    if not 0 <= value <= 99:
        raise ValueError(value)
    return ((value // 10) << 4) | (value % 10)


def mask16(data: bytes, offset: int = 0) -> int:
    """Little endian 16 bit extension mask (bit 0 = line 21, bit 8 = line 31)."""
    return data[offset] | (data[offset + 1] << 8)


def extensions_in(mask: int) -> set[int]:
    """Extension numbers whose bit is set in ``mask``."""
    return {ext for ext, bit in EXT_BIT.items() if mask >> bit & 1}


# Nibble -> character for dialled digits (TSET 0769:3A28).
_DIAL_DIGITS = {0x0: "P", 0xA: "0", 0xB: "B", 0xC: "C", 0xF: "."}


def _dial_digit(nibble: int) -> str:
    if 1 <= nibble <= 9:
        return str(nibble)
    return _DIAL_DIGITS.get(nibble, "?")


def _dial_byte(value: int) -> str:
    return _dial_digit(value >> 4) + _dial_digit(value & 0x0F)


# --- decoded data ----------------------------------------------------------


@dataclass(frozen=True)
class RawStatus:
    """Live state bytes read from the internal RAM."""

    ring_a: bytes
    trunk_state: bytes
    trunk_ring: bytes
    hook: bytes
    ring_b: bytes

    @property
    def on_hook_mask(self) -> int:
        return mask16(self.hook)

    @property
    def off_hook(self) -> set[int]:
        return extensions_in(~self.on_hook_mask & 0xFFFF)

    @property
    def ring_mask(self) -> int:
        """Ringing extensions in this sample (without trunk calls)."""
        return (mask16(self.ring_a) | mask16(self.ring_b)) & self.on_hook_mask

    def trunk_seized(self, index: int) -> bool:
        return bool(self.trunk_state[index] & TRUNK_SEIZED)

    def trunk_ringing(self, index: int) -> bool:
        state = self.trunk_state[index]
        return state > TRUNK_RING_THRESHOLD and not state & TRUNK_SEIZED

    def trunk_ring_mask(self, index: int) -> int:
        """Extensions rung by an incoming call on trunk ``index``."""
        if not self.trunk_ringing(index):
            return 0
        return mask16(self.trunk_ring, index * 2) & self.on_hook_mask

    def as_dict(self) -> dict[str, str]:
        return {
            "ring_a": self.ring_a.hex(),
            "trunk_state": self.trunk_state.hex(),
            "trunk_ring": self.trunk_ring.hex(),
            "hook": self.hook.hex(),
            "ring_b": self.ring_b.hex(),
        }


@dataclass(frozen=True)
class CallRecord:
    """One entry of the call log (outgoing calls over a trunk)."""

    address: int
    extension: str
    trunk: str
    number: str
    pulses: int
    duration: int
    start: datetime | None
    raw: bytes

    @classmethod
    def parse(cls, address: int, raw: bytes) -> CallRecord | None:
        if len(raw) != CALL_RECORD_SIZE:
            raise ValueError("call record must have 16 bytes")
        if raw in (b"\xff" * CALL_RECORD_SIZE, b"\x00" * CALL_RECORD_SIZE):
            return None
        number = "".join(_dial_byte(b) for b in raw[2:7])
        number = number.split(".", 1)[0]
        try:
            start: datetime | None = datetime(
                2000 + bcd(raw[15]) if bcd(raw[15]) < 90 else 1900 + bcd(raw[15]),
                bcd(raw[14]),
                bcd(raw[13]),
                bcd(raw[11]),
                bcd(raw[12]),
            )
        except ValueError:
            start = None
        return cls(
            address=address,
            extension=_dial_byte(raw[0]),
            trunk=_dial_byte(raw[1]),
            number=number,
            pulses=_bcd_word(raw[7], raw[8]),
            duration=_bcd_word(raw[9], raw[10]),
            start=start,
            raw=bytes(raw),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "extension": self.extension,
            "trunk": self.trunk,
            "number": self.number,
            "pulses": self.pulses,
            "duration": self.duration,
            "start": self.start.isoformat() if self.start else None,
            "raw": self.raw.hex(),
        }


def is_network_port(port: str) -> bool:
    """socket://host:port or rfc2217://host:port instead of a device path."""
    return "://" in port


def ext_index(ext: int) -> int:
    """0..15 for extensions 21..28, 31..38."""
    try:
        return EXT_BIT[ext]
    except KeyError:
        raise ValueError(f"no extension {ext}") from None


def trunk_index(trunk: int) -> int:
    try:
        return TRUNKS.index(trunk)
    except ValueError:
        raise ValueError(f"no trunk line {trunk}") from None


def decode_redirect(value: int) -> tuple[int, int] | None:
    """(code 53..56, target extension) or None (TSET 0B9A:5E9C)."""
    if not value & 0x80:
        return None
    code = 53 + ((value & 0x70) >> 4)
    target = (31 if value & 0x08 else 21) + (value & 0x07)
    return code, target


def encode_redirect(code: int | None, target: int | None = None) -> int:
    if code is None:
        return 0
    if code not in REDIRECT_MODES or target is None:
        raise ValueError("redirect needs code 53..56 and a target extension")
    index = ext_index(target)
    return 0x80 | (code - 53) << 4 | (0x08 if index >= 8 else 0) | index & 0x07


def decode_callback(value: int) -> int | None:
    """Target of a pending call-back (service 4), TSET 0B9A:5804."""
    if value & 0xF8 == 0x80:
        return 21 + (value & 0x07)
    if value & 0xF8 == 0x88:
        return 31 + (value & 0x07)
    if value & 0xF8 == 0xC8:
        return 91 + (value & 0x03)
    return None


def decode_alarm(data: bytes) -> tuple[int, int] | None:
    if 0xFF in data[:2]:
        return None
    hour, minute = bcd(data[0]), bcd(data[1])
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def encode_alarm(hour_minute: tuple[int, int] | None) -> bytes:
    if hour_minute is None:
        return ALARM_OFF
    hour, minute = hour_minute
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("invalid alarm time")
    return bytes((to_bcd(hour), to_bcd(minute)))


@dataclass(frozen=True)
class Services:
    """Decoded service block."""

    raw: dict[str, bytes]

    def redirect(self, ext: int) -> tuple[int, int] | None:
        return decode_redirect(self.raw["redirect"][ext_index(ext)])

    def callback(self, ext: int) -> int | None:
        return decode_callback(self.raw["callback"][ext_index(ext)])

    def alarm(self, ext: int, daily: bool) -> tuple[int, int] | None:
        data = self.raw["alarm_daily" if daily else "alarm_once"]
        offset = 2 * ext_index(ext)
        return decode_alarm(data[offset : offset + 2])

    def access_mask(self, trunk: int) -> int:
        return mask16(self.raw["access"], 2 * trunk_index(trunk))

    def access(self, ext: int, trunk: int) -> bool:
        return bool(self.access_mask(trunk) >> ext_index(ext) & 1)

    def general(self, trunk: int) -> bool:
        data = self.raw["general"]
        index = 2 * trunk_index(trunk)
        return data[index] > 0 and data[index + 1] > 0

    @property
    def parked(self) -> int:
        """Occupied parking places (1..6)."""
        return sum(1 for b in self.raw["park_trunk"] if b)

    @property
    def redirect_locked(self) -> bool:
        return self.raw["redirect_lock"][0] == 0xFF

    def as_dict(self) -> dict[str, str]:
        return {key: value.hex() for key, value in self.raw.items()}


def _bcd_word(high: int, low: int) -> int:
    text = f"{high:02X}{low:02X}"
    return int(text) if text.isdigit() else int(text, 16)


def calllog_count(oldest: int, write_ptr: int) -> int:
    """Number of records stored between the two ring buffer pointers."""
    size = CALLLOG_END - CALLLOG_BEGIN
    return ((write_ptr - oldest) % size) // CALL_RECORD_SIZE


def calllog_valid_ptr(ptr: int) -> bool:
    return (
        CALLLOG_BEGIN <= ptr < CALLLOG_END
        and (ptr - CALLLOG_BEGIN) % CALL_RECORD_SIZE == 0
    )


def calllog_previous(ptr: int) -> int:
    """Address of the record before ``ptr`` in the ring."""
    return (CALLLOG_END if ptr == CALLLOG_BEGIN else ptr) - CALL_RECORD_SIZE


def calllog_contains(ptr: int, oldest: int, write_ptr: int) -> bool:
    """True if ``ptr`` lies in the used part [oldest, write_ptr] of the ring."""
    size = CALLLOG_END - CALLLOG_BEGIN
    return (ptr - oldest) % size <= (write_ptr - oldest) % size


# --- client ----------------------------------------------------------------


class MLineClient:
    """Blocking client; use from an executor thread."""

    def __init__(
        self,
        port: str,
        *,
        timeout: float = 0.35,
        retries: int = 6,
        serial_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.port = port
        self._timeout = timeout
        self._retries = retries
        self._serial_factory = serial_factory or self._open_serial
        self._ser: Any = None
        self.lock = threading.RLock()

    # -- port handling --

    def _open_serial(self) -> Any:
        import serial  # pylint: disable=import-outside-toplevel

        if is_network_port(self.port):
            # Ethernet/RS-232 converter, e.g. socket://192.168.1.254:10001 or
            # rfc2217://...; set 2400 8N1 in the converter for a raw socket.
            return serial.serial_for_url(
                self.port,
                baudrate=BAUDRATE,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self._timeout,
                write_timeout=2,
            )
        ser = serial.Serial(
            port=self.port,
            baudrate=BAUDRATE,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self._timeout,
            write_timeout=2,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
            exclusive=True,
        )
        # The exchange's DSR input is wired to the PC's DTR.
        ser.dtr = True
        ser.rts = True
        return ser

    def _ensure_open(self) -> None:
        if self._ser is None:
            try:
                self._ser = self._serial_factory()
            except Exception as err:  # serial.SerialException, OSError
                raise MLineError(f"cannot open {self.port}: {err}") from err

    def close(self) -> None:
        with self.lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:  # pylint: disable=broad-except
                    pass
                self._ser = None

    # -- byte level --

    def _xfer(self, value: int) -> int | None:
        try:
            self._ser.write(bytes((value,)))
            data = self._ser.read(1)
        except Exception as err:  # serial.SerialException, OSError
            self.close()
            raise MLineError(f"serial error: {err}") from err
        return data[0] if data else None

    def _echo(self, value: int) -> bool:
        rx = self._xfer(value)
        if rx != value:
            _LOGGER.debug(
                "sent %#04x, got %s", value, "nothing" if rx is None else f"{rx:#04x}"
            )
            return False
        return True

    def _drain(self) -> None:
        """Throw away anything still in flight."""
        time.sleep(0.05)
        self._ser.reset_input_buffer()

    # -- protocol primitives --

    def _sync(self) -> None:
        for _ in range(self._retries * 2):
            if self._echo(_S) and self._echo(_T):
                return
            self._drain()
        raise MLineTimeout("exchange does not answer the S/T handshake")

    def _address(self, address: int) -> None:
        for _ in range(self._retries):
            if (
                self._echo(_A)
                and self._echo(address & 0xFF)
                and self._echo(address >> 8 & 0xFF)
            ):
                return
            self._drain()
        raise MLineTimeout(f"cannot set address {address:#06x}")

    def _end(self, command: int) -> None:
        for _ in range(self._retries):
            if self._echo(_E):
                rx = self._xfer(command)
                if rx == command:
                    return
                if rx == _REJECT_END:
                    raise MLineRejected(f"exchange rejected end command {command:#04x}")
                if command in APPLY_COMMANDS:
                    # Seen on a real M-LINE: after "apply configuration" it stores
                    # the data and stays silent for ~10-15 s instead of echoing.
                    self._wait_ready()
                    return
            self._drain()
        raise MLineTimeout("exchange does not answer the end command")

    def _wait_ready(self) -> None:
        """Wait until the exchange answers a session handshake again."""
        deadline = time.monotonic() + APPLY_WAIT
        while time.monotonic() < deadline:
            self._drain()
            if self._echo(_S) and self._echo(_T):
                self._end(END_EXIT)
                return
            time.sleep(0.5)
        raise MLineTimeout(f"exchange still busy {APPLY_WAIT:.0f} s after applying settings")

    @contextmanager
    def session(self, end_command: int = END_EXIT) -> Iterator[MLineClient]:
        """Open a session; everything inside must use read()/write()."""
        with self.lock:
            self._ensure_open()
            try:
                self._drain()
                self._sync()
                yield self
                self._end(end_command)
            except Exception:
                if self._ser is not None:
                    try:
                        self._end(END_EXIT)
                    except Exception:  # pylint: disable=broad-except
                        pass
                self.close()
                raise

    # -- memory access (inside a session) --

    def read(self, address: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if address < 0 or address + length > 0x10000:
            raise ValueError("address range outside 0x0000-0xFFFF")
        out = bytearray()
        failures = 0
        while len(out) < length:
            addr = address + len(out)
            self._address(addr)
            for _ in range(min(READ_BLOCK, length - len(out))):
                rx = self._xfer(_R)
                if rx is None:
                    failures += 1
                    if failures > self._retries:
                        raise MLineTimeout(f"read timeout at {address + len(out):#06x}")
                    self._drain()
                    break
                out.append(rx)
                failures = 0
        return bytes(out)

    def write(self, address: int, data: bytes) -> None:
        if address < 0 or address + len(data) > 0x10000:
            raise ValueError("address range outside 0x0000-0xFFFF")
        index = 0
        failures = 0
        need_address = True
        while index < len(data):
            if need_address:
                self._address(address + index)
                need_address = False
            if self._echo(_W):
                rx = self._xfer(data[index])
                if rx == data[index]:
                    index += 1
                    failures = 0
                    continue
                if rx == _REJECT_WRITE:
                    raise MLineRejected(f"write rejected at {address + index:#06x}")
            failures += 1
            if failures > self._retries:
                raise MLineTimeout(f"write timeout at {address + index:#06x}")
            self._drain()
            need_address = True

    def ping(self) -> None:
        """Open a session and read one byte; raises when nobody answers."""
        with self.session() as pbx:
            pbx.read_version()

    # -- high level (inside a session) --

    def read_status(self) -> RawStatus:
        return RawStatus(
            ring_a=self.read(*RAM_RING_A),
            trunk_state=self.read(*RAM_TRUNK_STATE),
            trunk_ring=self.read(*RAM_TRUNK_RING),
            hook=self.read(*RAM_HOOK),
            ring_b=self.read(*RAM_RING_B),
        )

    def read_services(self) -> Services:
        return Services({key: self.read(*region) for key, region in SERVICE_REGIONS.items()})

    def modify(self, address: int, length: int, change: Callable[[bytes], bytes]) -> bytes:
        """Read-modify-write inside the current session; returns the new bytes."""
        old = self.read(address, length)
        new = change(old)
        if len(new) != length:
            raise ValueError("modify must keep the length")
        # write only the bytes that differ
        index = 0
        while index < length:
            if new[index] == old[index]:
                index += 1
                continue
            end = index
            while end < length and new[end] != old[end]:
                end += 1
            self.write(address + index, new[index:end])
            index = end
        return new

    def read_version(self) -> int:
        return self.read(ADDR_VERSION, 1)[0]

    def read_clock(self) -> datetime | None:
        raw = self.read(ADDR_CLOCK, 6)
        try:
            return datetime(
                2000 + bcd(raw[5]) if bcd(raw[5]) < 90 else 1900 + bcd(raw[5]),
                bcd(raw[4]),
                bcd(raw[3]),
                bcd(raw[0]),
                bcd(raw[1]),
                bcd(raw[2]),
            )
        except ValueError:
            _LOGGER.debug("invalid clock bytes %s", raw.hex())
            return None

    def read_calllog_pointers(self) -> tuple[int, int]:
        """Return (oldest record, write pointer)."""
        raw = self.read(ADDR_CALLLOG_HEADER, 8)
        return raw[4] | raw[5] << 8, raw[0] | raw[1] << 8

    def read_call_records(
        self, start: int, stop: int, max_records: int | None = None
    ) -> tuple[list[CallRecord], int]:
        """Read records from ``start`` up to (not including) ``stop``.

        Returns the parsed records and the pointer where reading stopped.
        """
        size = CALLLOG_END - CALLLOG_BEGIN
        count = ((stop - start) % size) // CALL_RECORD_SIZE
        if max_records is not None:
            count = min(count, max_records)
        records: list[CallRecord] = []
        ptr = start
        remaining = count
        while remaining:
            run = min(remaining, (CALLLOG_END - ptr) // CALL_RECORD_SIZE)
            data = self.read(ptr, run * CALL_RECORD_SIZE)
            for i in range(run):
                addr = ptr + i * CALL_RECORD_SIZE
                rec = CallRecord.parse(
                    addr, data[i * CALL_RECORD_SIZE : (i + 1) * CALL_RECORD_SIZE]
                )
                if rec is not None:
                    records.append(rec)
            ptr += run * CALL_RECORD_SIZE
            if ptr >= CALLLOG_END:
                ptr = CALLLOG_BEGIN
            remaining -= run
        return records, ptr

    # -- complete operations (own session) --

    def set_clock(self, when: datetime) -> None:
        """Set date and time of the exchange (TSET: Zapiš / Datum a čas)."""
        data = bytes(
            (
                to_bcd(when.hour),
                to_bcd(when.minute),
                to_bcd(when.second),
                to_bcd(when.day),
                to_bcd(when.month),
                to_bcd(when.year % 100),
            )
        )
        with self.session(END_APPLY_CLOCK):
            self.write(ADDR_CLOCK, data)

    # Services; each call is one session ended with 'X' like TSET does.

    def set_redirect(self, ext: int, code: int | None, target: int | None = None) -> None:
        value = encode_redirect(code, target)
        with self.session():
            self.write(SVC_REDIRECT[0] + ext_index(ext), bytes((value,)))

    def cancel_callback(self, ext: int) -> None:
        with self.session():
            self.write(SVC_CALLBACK[0] + ext_index(ext), b"\x00")

    def set_alarm(self, ext: int, daily: bool, hour_minute: tuple[int, int] | None) -> None:
        base = (SVC_ALARM_DAILY if daily else SVC_ALARM_ONCE)[0]
        with self.session():
            self.write(base + 2 * ext_index(ext), encode_alarm(hour_minute))

    def set_access(self, ext: int, trunk: int, enabled: bool) -> None:
        bit = 1 << ext_index(ext)

        def change(old: bytes) -> bytes:
            mask = mask16(old)
            mask = mask | bit if enabled else mask & ~bit
            return bytes((mask & 0xFF, mask >> 8))

        with self.session():
            self.modify(SVC_ACCESS[0] + 2 * trunk_index(trunk), 2, change)

    def cancel_general(self, trunk: int | None = None) -> None:
        with self.session():
            if trunk is None:
                self.write(SVC_GENERAL[0], bytes(SVC_GENERAL[1]))
            else:
                self.write(SVC_GENERAL[0] + 2 * trunk_index(trunk), b"\x00\x00")

    def clear_parking(self) -> None:
        with self.session():
            self.write(SVC_PARK_TRUNK[0], bytes(SVC_PARK_TRUNK[1]))
            self.write(SVC_PARK_EXT[0], bytes(SVC_PARK_EXT[1]))

    def cancel_all(self, kind: str) -> None:
        """Like 72 6x from a privileged phone: redirects, callbacks, access, alarms."""
        regions = {
            "redirects": [(SVC_REDIRECT, 0x00)],
            "callbacks": [(SVC_CALLBACK, 0x00)],
            "access": [(SVC_ACCESS, 0x00)],
            "alarms": [(SVC_ALARM_ONCE, 0xFF), (SVC_ALARM_DAILY, 0xFF)],
        }[kind]
        with self.session():
            for (address, length), fill in regions:
                self.write(address, bytes((fill,)) * length)

    def read_config(self) -> dict[str, bytes]:
        """Inside a session: all configuration regions."""
        return {key: self.read(*region) for key, region in CONFIG_REGIONS.items()}

    def modify_config(self, key: str, change: Callable[[bytes], bytes]) -> None:
        """Change one configuration region and make the exchange apply it."""
        address, length = CONFIG_REGIONS[key]
        with self.session(END_APPLY_CONFIG):
            self.modify(address, length, change)

    def set_day_night(self, night: bool, hour_minute: tuple[int, int]) -> None:
        """Time when day (or night) mode starts."""
        offset = 2 if night else 0
        data = encode_alarm(hour_minute)
        self.modify_config(
            "day_night", lambda old: old[:offset] + data + old[offset + 2 :]
        )

    def restore_services(self, snapshot: dict[str, bytes], when: datetime) -> None:
        """After a power loss: set the clock and write saved services back."""
        self.set_clock(when)
        with self.session():
            for key in RESTORED_SERVICES:
                data = snapshot.get(key)
                address, length = SERVICE_REGIONS[key]
                if data is not None and len(data) == length:
                    self.modify(address, length, lambda _old, new=data: new)

    def dump(self, address: int, length: int) -> bytes:
        with self.session():
            return self.read(address, length)
