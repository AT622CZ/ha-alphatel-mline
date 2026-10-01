#!/usr/bin/env python3
"""Command line tool for testing the Alphatel M-LINE serial link.

Needs only pyserial:  pip install pyserial

    python3 /config/custom_components/mline/tools/mline_cli.py /dev/ttyUSB0 info
    python3 /config/custom_components/mline/tools/mline_cli.py /dev/ttyUSB0 monitor        # watch line states live
    python3 /config/custom_components/mline/tools/mline_cli.py /dev/ttyUSB0 calls 10       # last 10 call records
    python3 /config/custom_components/mline/tools/mline_cli.py /dev/ttyUSB0 dump 0x81e0 32
    python3 /config/custom_components/mline/tools/mline_cli.py /dev/ttyUSB0 settime        # write PC time into PBX
"""

from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import logging
from pathlib import Path
import sys
import time

def _find(*parts: str) -> Path:
    """custom_components/... in this folder or any parent (e.g. /config)."""
    here = Path(__file__).resolve()
    for folder in (here.parent, *here.parents):
        candidate = folder.joinpath("custom_components", *parts)
        if candidate.exists():
            return candidate
    raise SystemExit("custom_components/" + "/".join(parts) + " not found")


_spec = importlib.util.spec_from_file_location("mline_protocol", _find("mline", "protocol.py"))
assert _spec and _spec.loader
proto = importlib.util.module_from_spec(_spec)
sys.modules["mline_protocol"] = proto
_spec.loader.exec_module(proto)


def _hexdump(address: int, data: bytes) -> None:
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print(f"{address + off:04X}  {chunk.hex(' '):<47}  {text}")


def _describe(raw) -> str:
    parts = [
        "vyvěšeno: " + (",".join(map(str, sorted(raw.off_hook))) or "-"),
        "zvoní: " + (",".join(map(str, sorted(proto.extensions_in(raw.ring_mask)))) or "-"),
    ]
    trunks = []
    for i, trunk in enumerate(proto.TRUNKS):
        flag = "B" if raw.trunk_seized(i) else ("R" if raw.trunk_ringing(i) else "-")
        trunks.append(f"{trunk}:{flag}")
    parts.append("stl " + " ".join(trunks))
    return " | ".join(parts)


def cmd_info(client, args) -> None:
    with client.session() as pbx:
        version = pbx.read_version()
        clock = pbx.read_clock()
        oldest, write_ptr = pbx.read_calllog_pointers()
    print(f"firmware byte : {version:#04x}")
    print(f"clock         : {clock}")
    print(f"call log      : oldest {oldest:#06x}  write {write_ptr:#06x}")
    if proto.calllog_valid_ptr(oldest) and proto.calllog_valid_ptr(write_ptr):
        count = proto.calllog_count(oldest, write_ptr)
        print(f"records       : {count} / {proto.CALLLOG_CAPACITY}")


def cmd_status(client, args) -> None:
    with client.session() as pbx:
        raw = pbx.read_status()
    print(" ".join(f"{k}={v}" for k, v in raw.as_dict().items()))
    print(_describe(raw))


def cmd_monitor(client, args) -> None:
    last = None
    while True:
        started = time.monotonic()
        try:
            with client.session() as pbx:
                raw = pbx.read_status()
        except proto.MLineError as err:
            print(f"{datetime.now():%H:%M:%S} error: {err}")
            time.sleep(2)
            continue
        if raw != last:
            dump = " ".join(f"{k}={v}" for k, v in raw.as_dict().items())
            print(f"{datetime.now():%H:%M:%S} {dump}\n         {_describe(raw)}")
            last = raw
        time.sleep(max(0.0, args.interval - (time.monotonic() - started)))


def cmd_calls(client, args) -> None:
    with client.session() as pbx:
        oldest, write_ptr = pbx.read_calllog_pointers()
        size = proto.CALLLOG_END - proto.CALLLOG_BEGIN
        count = min(args.count, proto.calllog_count(oldest, write_ptr))
        start = proto.CALLLOG_BEGIN + (
            write_ptr - proto.CALLLOG_BEGIN - count * proto.CALL_RECORD_SIZE
        ) % size
        records, _ = pbx.read_call_records(start, write_ptr)
    print("Ml Sl Tel.cislo       TImp  Sec  Zacatek")
    for rec in records:
        when = rec.start.strftime("%H:%M %d/%m/%y") if rec.start else "?"
        print(
            f"{rec.extension} {rec.trunk} {rec.number:<15} {rec.pulses:4d} {rec.duration:4d}  {when}"
        )


def cmd_dump(client, args) -> None:
    address = int(args.address, 0)
    length = int(args.length, 0)
    _hexdump(address, client.dump(address, length))


def cmd_settime(client, args) -> None:
    now = datetime.now()
    client.set_clock(now)
    print(f"clock set to {now:%Y-%m-%d %H:%M:%S}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("port", help="serial port, e.g. /dev/ttyUSB0 or COM3")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("info").set_defaults(func=cmd_info)
    sub.add_parser("status").set_defaults(func=cmd_status)
    p = sub.add_parser("monitor")
    p.add_argument("-i", "--interval", type=float, default=1.0)
    p.set_defaults(func=cmd_monitor)
    p = sub.add_parser("calls")
    p.add_argument("count", type=int, nargs="?", default=20)
    p.set_defaults(func=cmd_calls)
    p = sub.add_parser("dump")
    p.add_argument("address")
    p.add_argument("length", nargs="?", default="16")
    p.set_defaults(func=cmd_dump)
    sub.add_parser("settime").set_defaults(func=cmd_settime)
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    client = proto.MLineClient(args.port)
    try:
        args.func(client, args)
    except KeyboardInterrupt:
        pass
    finally:
        client.close()


if __name__ == "__main__":
    main()
