"""Wire ABI of byt/pru/rpm_iface.h (dali-driver branch).

Messages are individual little-endian 32-bit words in one SEQPACKET record.
DALI frame values are right-aligned integers, transmitted MSB first.
"""
from dataclasses import dataclass
from enum import IntEnum
import struct
from typing import Optional

from .exceptions import ProtocolError


class CommandCode(IntEnum):
    eCmdDaliTransmit = 8


class EventCode(IntEnum):
    eDaliTxOk = 18
    eDaliTxCollision = 19
    eDaliInternalError = 20
    eDaliBusy = 21
    eDaliLineBusy = 22
    eDaliReceived = 23
    eDaliRxError = 24
    eDaliTxNotMirrored = 25


STATUS = struct.Struct("<I")
FRAME = struct.Struct("<III")
MAX_PACKET = FRAME.size

TX_EVENTS = frozenset({
    EventCode.eDaliTxOk,
    EventCode.eDaliTxCollision,
    EventCode.eDaliInternalError,
    EventCode.eDaliBusy,
    EventCode.eDaliLineBusy,
    EventCode.eDaliTxNotMirrored,
})


@dataclass(frozen=True)
class Event:
    code: EventCode
    bit_count: Optional[int] = None
    frame: Optional[int] = None


def _validate_frame(bit_count: int, frame: int) -> None:
    if type(bit_count) is not int or not 1 <= bit_count <= 32:
        raise ValueError("bit_count must be an integer in 1..32")
    if type(frame) is not int or not 0 <= frame < (1 << bit_count):
        raise ValueError("frame must be a nonnegative integer fitting bit_count")


def encode_transmit(bit_count: int, frame: int) -> bytes:
    """Encode exactly one transmit record (12 bytes)."""
    _validate_frame(bit_count, frame)
    return FRAME.pack(CommandCode.eCmdDaliTransmit, bit_count, frame)


def decode_event(packet: bytes) -> Event:
    """Validate one complete event; reject unknown codes and wrong lengths."""
    if len(packet) not in (STATUS.size, FRAME.size):
        raise ProtocolError(f"invalid event packet size: {len(packet)}")
    raw_code = STATUS.unpack_from(packet)[0]
    try:
        code = EventCode(raw_code)
    except ValueError as exc:
        raise ProtocolError(f"unknown DALI event: {raw_code}") from exc
    if code == EventCode.eDaliReceived:
        if len(packet) != FRAME.size:
            raise ProtocolError("eDaliReceived requires a frame payload")
        _, bits, value = FRAME.unpack(packet)
        try:
            _validate_frame(bits, value)
        except ValueError as exc:
            raise ProtocolError("invalid received frame payload") from exc
        return Event(code, bits, value)
    if len(packet) != STATUS.size:
        raise ProtocolError(f"{code.name} must not carry a payload")
    return Event(code)
