"""Pure packet encoding/decoding for the ACR binary host interface.
No sockets here, so every function can be unit-tested against the manual."""
import struct
from typing import Dict, List, Mapping, Optional

HDR_PACKET = 0x00
HDR_MOVE = 0x04
HDR_SET_BIT = 0x1C
HDR_CLR_BIT = 0x1D
GET_LONG, SET_LONG, GET_IEEE, SET_IEEE = 0x88, 0x89, 0x8A, 0x8B

LONG, IEEE32 = "long", "ieee32"


def norm_type(var_type: str) -> str:
    v = str(var_type).lower()
    if v in ("long", "int", "l"):
        return LONG
    if v in ("ieee32", "ieee", "float", "f"):
        return IEEE32
    raise ValueError(f"unknown var_type {var_type!r} (use 'long' or 'ieee32')")


def pad4(data: bytes) -> bytes:
    return bytes(data) + b"\x00" * (-len(data) % 4)


def _u16(v: int, what: str) -> int:
    if not 0 <= int(v) <= 0xFFFF:
        raise ValueError(f"{what} must fit in 16 bits, got {v}")
    return int(v)


def encode_value(value, var_type: str) -> bytes:
    """4 bytes, low-order byte first. LONGs are signed (unsigned 32-bit also accepted)."""
    if norm_type(var_type) == IEEE32:
        try:
            return struct.pack("<f", float(value))
        except OverflowError:
            raise ValueError(f"{value} does not fit in IEEE32")
    v = int(round(value))
    if -2**31 <= v < 2**31:
        return struct.pack("<i", v)
    if 0 <= v < 2**32:
        return struct.pack("<I", v)
    raise ValueError(f"{value} does not fit in a 32-bit long")


def decode_value(raw: bytes, var_type: str, unsigned: bool = False):
    if len(raw) != 4:
        raise ValueError("need exactly 4 bytes")
    if norm_type(var_type) == IEEE32:
        return struct.unpack("<f", raw)[0]
    return struct.unpack("<I" if unsigned else "<i", raw)[0]


# ---- single-bit commands (guide p.120: 4 bytes, last byte 0x00) -----------
def encode_set_bit(bit: int) -> bytes:
    return struct.pack("<BHB", HDR_SET_BIT, _u16(bit, "bit"), 0)


def encode_clr_bit(bit: int) -> bytes:
    return struct.pack("<BHB", HDR_CLR_BIT, _u16(bit, "bit"), 0)


# ---- parameter access (guide p.103-105) ------------------------------------
def encode_get_param(index: int, var_type: str) -> bytes:
    pid = GET_LONG if norm_type(var_type) == LONG else GET_IEEE
    return struct.pack("<BBH", HDR_PACKET, pid, _u16(index, "parameter index"))


def encode_set_param(index: int, value, var_type: str) -> bytes:
    pid = SET_LONG if norm_type(var_type) == LONG else SET_IEEE
    return struct.pack("<BBH", HDR_PACKET, pid, _u16(index, "parameter index")) \
        + encode_value(value, var_type)


# ---- group packets (guide p.101-103) ---------------------------------------
def encode_group_request(group: int, index: int, mask: int) -> bytes:
    return bytes([HDR_PACKET, group & 0xFF, index & 0xFF, mask & 0xFF])


def mask_positions(mask: int) -> List[int]:
    return [i for i in range(8) if mask >> i & 1]


# ---- binary move (guide p.113-117) -----------------------------------------
def encode_move(targets: Mapping[int, float], *, relative: bool, var_type: str = IEEE32,
                vel: Optional[float] = None, acc: Optional[float] = None,
                master: int = 0, fov_lockout: bool = True, stp_ramp: bool = True) -> bytes:
    """Linear move of one or more slaves on one master.

    Layout: 0x04, HeaderCode0..3, zero-padded to 8 bytes (same framing the old
    library used), then 4-byte fields in the order the guide specifies:
    VEL, ACC/DEC, then slave targets in ascending slave order.
    Note: header code bit meanings differ if the 'rapid move modes' master flag is on.
    """
    if not targets:
        raise ValueError("no targets")
    if not 0 <= master <= 7:
        raise ValueError("master must be 0..7 for this packet format")
    for s in targets:
        if not 0 <= s <= 7:
            raise ValueError(f"slave {s} out of range 0..7")
    for name, v in (("vel", vel), ("acc", acc)):
        if v is not None and not v > 0:
            raise ValueError(f"{name} must be > 0 (or None to use controller defaults)")
    vt = norm_type(var_type)

    code0 = 0x08                      # bit3: header code 3 present
    code0 |= 0x02 if fov_lockout else 0   # bit1: FOV forced to 1.0
    code0 |= 0x04 if stp_ramp else 0      # bit2: STP = DEC
    code0 |= 0x10 if vel is not None else 0   # bit4: VEL field present
    code0 |= 0x20 if acc is not None else 0   # bit5: ACC/DEC field present
    code1 = master & 0x07
    code2 = 0
    for s in targets:
        code2 |= 1 << s
    code3 = (0x01 if relative else 0) | (0x04 if vt == IEEE32 else 0)

    out = pad4(bytes([HDR_MOVE, code0, code1, code2, code3]))
    if vel is not None:
        out += encode_value(vel, IEEE32)
    if acc is not None:
        out += encode_value(acc, IEEE32)
    for s in sorted(targets):
        out += encode_value(targets[s], vt)
    assert len(out) % 4 == 0
    return out
