"""Bit and parameter addresses used by the ACR binary interface.

Sources (all from the Parker ACR Programmer's Guide unless noted):

* Axis flags come in blocks of 32 bits per axis (8465 = axis 0 drive-enable,
  8497 = axis 1 ...; 8467/8499 = Kill-All-Motion-Request for axes 0/1).
* Master 0..7 "Kill All Moves" = 522 + 32*m; masters 8..15 = 7434 + 32*(m-8).
* Master In Motion = bit 516 (master 0); Found Home = 16134 (axis 0) / 16166 (axis 1),
  so the +32/axis stride is confirmed for that block.
* Jog Active (bit 792) is quoted for axis 0; its +32/axis stride is ASSUMED.
* Flag bit n is readable as bit (n % 32) of parameter P(4096 + n // 32)
  (P4096 = bits 0-31, P4097 = bits 32-63 -- see the P4097 output example).
* Axis parameters: P12288 + 256*axis + offset. Offset 0 = current position,
  2 = actual (encoder) position, 4 = hardware capture (P12292/P12548/P12804
  in the guide confirm the 256 stride).

Anything marked ASSUMED should be confirmed once against your controller
(ACR-View > Status Panels > Bit Status) -- see selftest.py.
"""

FLAG_PARAM_BASE = 4096
AXIS_PARAM_BASE = 12288
AXIS_PARAM_STRIDE = 256
AXIS_FLAG_STRIDE = 32
MAX_PARAM_AXES = 8          # parameter block documented as P12288-P14199 (axes 0-7)
MAX_AXES = 16


class AxisParam:
    CURRENT_POSITION = 0    # LONG, encoder counts (commanded)
    ACTUAL_POSITION = 2     # LONG, encoder counts (feedback)
    HW_CAPTURE = 4
    PPU = 87                # FLOAT, pulses per unit (P12375 for axis 0, per the guide's teach example)


class AxisBit:
    """Bit numbers for AXIS 0. Use axis_flag() to get the number for another axis."""
    NOT_IN_POSITION = 768           # guide's INH -768 example (not used for waits)
    JOG_ACTIVE = 792
    FOUND_HOME = 16134              # guide: 16134 = X (axis 0), 16166 = Y (axis 1)
    DRIVE_ENABLE = 8465
    KILL_ALL_MOTION_REQUEST = 8467


def axis_flag(axis_number: int, axis0_bit: int) -> int:
    if not 0 <= axis_number < MAX_AXES:
        raise ValueError(f"axis number must be 0..15, got {axis_number}")
    return axis0_bit + AXIS_FLAG_STRIDE * axis_number


def axis_param(axis_number: int, offset: int) -> int:
    if not 0 <= axis_number < MAX_PARAM_AXES:
        raise ValueError("axis parameters are only mapped here for axes 0..7")
    return AXIS_PARAM_BASE + AXIS_PARAM_STRIDE * axis_number + offset


def master_base(master: int) -> int:
    if not 0 <= master < 16:
        raise ValueError("master must be 0..15")
    return 512 + 32 * master if master < 8 else 7424 + 32 * (master - 8)


def master_kill_all_moves(master: int) -> int:
    return master_base(master) + 10          # 522 for master 0 (guide table)


def master_stop_all_moves(master: int) -> int:
    """Master 'Stop All Moves' flag = Kill All Moves + 1 (523 for master 0). The guide says
    it decelerates using DEC, then sets Kill All Moves and clears itself."""
    return master_base(master) + 11


def master_stop_all_moves(master: int) -> int:
    """Master 'Stop All Moves' flag: decelerates the coordinated move at DEC, then sets
    Kill All Moves and clears itself (guide p.15). Bit 523 for master 0 is taken from the
    Lego cart's old code (master base + 11); the guide's table lists only Kill All Moves."""
    return master_base(master) + 11


def master_stop_all_moves(master: int) -> int:
    """Master 'Stop All Moves' flag (523 for master 0 -- the bit the old Lego code used).
    Guide: decelerates the coordinated move at DEC, then latches Kill All Moves."""
    return master_base(master) + 11


def master_in_motion(master: int) -> int:
    """Master 'IN MOTION' flag: bit 516 for master 0 (guide: INH -516 waits for
    the master to stop). Masters 1-7 follow the +32 stride; 8-15 are assumed."""
    return master_base(master) + 4


def flag_word_and_bit(bit: int):
    """Return (parameter index, bit position) that holds flag `bit`."""
    return FLAG_PARAM_BASE + bit // 32, bit % 32
