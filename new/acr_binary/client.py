"""Socket client for the ACR binary host interface (same role as the old
BinaryCommunication class, with framing, typing and wait fixes)."""
import socket
import threading
import time
from typing import Dict, List, Mapping, Optional, Sequence

from . import protocol as P
from .addresses import (AxisBit, AxisParam, axis_flag, axis_param, flag_word_and_bit,
                        master_in_motion, master_kill_all_moves, master_stop_all_moves)
from .network import Axis, Controller


class ACRError(Exception): pass
class ACRConnectionError(ACRError): pass
class ACRTimeout(ACRError): pass
class ACRMotionBlocked(ACRError): """Kill-All-Motion/Moves is active; motion is refused or was killed."""
class ACRMotionNotStarted(ACRError): pass
class ACRDriveError(ACRError): pass


class BinaryCommunication:
    def __init__(self):
        self.controller: Optional[Controller] = None
        self._sock: Optional[socket.socket] = None
        self._rx = bytearray()
        self._lock = threading.RLock()

    # ------------------------------------------------------------ connection
    def connect(self, controller: Controller):
        self.disconnect()
        self.controller = controller
        try:
            s = socket.create_connection((controller.ip, controller.port), timeout=controller.timeout)
        except OSError as e:
            raise ACRConnectionError(f"cannot connect to {controller.ip}:{controller.port}: {e}") from e
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(controller.timeout)
        self._sock, self._rx = s, bytearray()

    def disconnect(self):
        """Graceful close (the manual asks for shutdown before close so the
        controller frees its socket)."""
        with self._lock:
            s, self._sock = self._sock, None
            if s is None:
                return
            try:
                s.shutdown(socket.SHUT_WR)
                s.settimeout(0.5)
                while s.recv(4096):
                    pass
            except OSError:
                pass
            finally:
                s.close()

    def __enter__(self): return self
    def __exit__(self, *exc): self.disconnect()

    # ------------------------------------------------------------- low level
    def _require(self):
        if self._sock is None:
            raise ACRConnectionError("not connected")
        return self._sock

    def _send(self, data: bytes):
        if len(data) % 4:
            raise ValueError("binary packets must be a multiple of 4 bytes on the managed port")
        s = self._require()
        try:
            s.sendall(data)
        except OSError as e:
            raise ACRConnectionError(str(e)) from e
        gap = self.controller.command_gap
        if gap:
            time.sleep(gap)

    def _drain(self):
        s = self._require()
        s.setblocking(False)
        try:
            while True:
                if not s.recv(4096):
                    raise ACRConnectionError("controller closed the connection")
        except (BlockingIOError, InterruptedError):
            pass
        except OSError as e:
            raise ACRConnectionError(str(e)) from e
        finally:
            s.settimeout(self.controller.timeout)
        self._rx.clear()

    def _await(self, header: bytes, n_after: int) -> bytes:
        """Read until `header` (echo of our request) has been seen, skipping any
        ASCII/echo bytes in front of it (manual p.102), then return n_after bytes."""
        s = self._require()
        deadline = time.monotonic() + self.controller.timeout
        while True:
            i = self._rx.find(header)
            if i >= 0 and len(self._rx) >= i + len(header) + n_after:
                start = i + len(header)
                data = bytes(self._rx[start:start + n_after])
                del self._rx[:start + n_after]
                return data
            left = deadline - time.monotonic()
            if left <= 0:
                raise ACRTimeout(f"no reply to {header.hex()} within {self.controller.timeout}s")
            s.settimeout(left)
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                continue
            except OSError as e:
                raise ACRConnectionError(str(e)) from e
            if not chunk:
                raise ACRConnectionError("controller closed the connection")
            self._rx.extend(chunk)
            if len(self._rx) > 65536:
                del self._rx[:-4096]

    def _transact(self, request: bytes, n_after: int) -> bytes:
        with self._lock:
            self._drain()
            self._send(request)
            return self._await(request[:4], n_after)

    # ----------------------------------------------------------------- bits
    def set_bit(self, bit: int):
        with self._lock:
            self._send(P.encode_set_bit(bit))

    def clr_bit(self, bit: int):
        with self._lock:
            self._send(P.encode_clr_bit(bit))

    def read_bit(self, bit: int) -> bool:
        index, pos = flag_word_and_bit(bit)
        word = self.get_parameter(index, "long", unsigned=True)
        return bool(word >> pos & 1)

    def wait_for_bit(self, bit: int, state: bool = True, timeout: float = 10.0, poll: float = 0.02) -> bool:
        end = time.monotonic() + timeout
        while True:
            if self.read_bit(bit) == state:
                return True
            if time.monotonic() >= end:
                raise ACRTimeout(f"bit {bit} did not become {int(state)} within {timeout}s")
            time.sleep(poll)

    # ----------------------------------------------------------- parameters
    def get_parameter(self, index: int, var_type: str, unsigned: bool = False):
        """var_type is mandatory on purpose: reading a LONG as IEEE32 (or the
        reverse) silently returns garbage."""
        raw = self._transact(P.encode_get_param(index, var_type), 4)
        return P.decode_value(raw, var_type, unsigned)

    def set_parameter(self, index: int, value, var_type: str):
        with self._lock:
            self._send(P.encode_set_param(index, value, var_type))

    def read_group(self, group: int, index: int, mask: int, var_type: str = "long") -> Dict[int, float]:
        """Binary data packet: one round trip for several fields. Returns {mask bit: value}."""
        pos = P.mask_positions(mask)
        raw = self._transact(P.encode_group_request(group, index, mask), 4 * len(pos))
        return {p: P.decode_value(raw[4 * k:4 * k + 4], var_type) for k, p in enumerate(pos)}

    # ------------------------------------------------------------- position
    def read_ppu(self, axis: Axis) -> float:
        """Controller's pulses-per-unit for this axis (P12375 for axis 0; the guide's
        teach example divides P12290 by it). Stored as a float."""
        return self.get_parameter(axis_param(axis.number, AxisParam.PPU), "ieee32")

    def get_position_counts(self, axis: Axis):
        return self.get_parameter(axis_param(axis.number, AxisParam.ACTUAL_POSITION),
                                  axis.position_var_type)

    def get_position(self, axis: Axis) -> float:
        """Actual position in programming units (counts if axis.ppu is unset)."""
        c = self.get_position_counts(axis)
        return c / axis.ppu if axis.ppu else float(c)

    def get_positions(self, axes: Sequence[Axis]) -> Dict[int, float]:
        """All axes (0-7) in one round trip, via group 0x30 / index 2."""
        mask = 0
        for a in axes:
            if a.number > 7:
                raise ValueError("get_positions supports axes 0..7")
            mask |= 1 << a.number
        vals = self.read_group(0x30, AxisParam.ACTUAL_POSITION, mask, "long")
        return {a.number: vals[a.number] / a.ppu if a.ppu else float(vals[a.number]) for a in axes}

    # ---------------------------------------------------------------- status
    def is_homed(self, axis: Axis) -> bool:
        """'Found Home' flag (16134 for axis 0)."""
        return self.read_bit(axis_flag(axis.number, AxisBit.FOUND_HOME))

    def is_moving(self, axis: Axis) -> bool:
        """Master In Motion (coordinated/binary moves) or Jog Active."""
        return (self.read_bit(master_in_motion(axis.master))
                or self.read_bit(axis_flag(axis.number, AxisBit.JOG_ACTIVE)))

    # ---------------------------------------------------------------- drive
    def is_drive_enabled(self, axis: Axis) -> bool:
        return self.read_bit(axis_flag(axis.number, AxisBit.DRIVE_ENABLE))

    def enable_drive(self, axis: Axis, timeout: float = 2.0):
        bit = axis_flag(axis.number, AxisBit.DRIVE_ENABLE)
        self.set_bit(bit)
        try:
            self.wait_for_bit(bit, True, timeout)
        except ACRTimeout:
            raise ACRDriveError(f"axis {axis.number} did not report drive enabled (fault?)") from None
        self.clear_stop(axis)

    def disable_drive(self, axis: Axis):
        self.clr_bit(axis_flag(axis.number, AxisBit.DRIVE_ENABLE))

    # ----------------------------------------------------------------- stop
    def is_stopped(self, axis: Axis) -> bool:
        """True if a kill is latched for this axis or its master."""
        return (self.read_bit(axis_flag(axis.number, AxisBit.KILL_ALL_MOTION_REQUEST))
                or self.read_bit(master_kill_all_moves(axis.master)))

    def stop(self, axis: Axis, wait: bool = True, timeout: float = 5.0):
        """Set Kill-All-Motion-Request: axis decelerates at HLDEC and ALL motion on
        the same master is blocked until clear_stop() is called."""
        self.set_bit(axis_flag(axis.number, AxisBit.KILL_ALL_MOTION_REQUEST))
        if wait:
            self._wait_idle(axis, timeout, ignore_kill=True)

    def kill_moves(self, axis: Axis):
        """Immediate: set the master's Kill All Moves flag (no deceleration ramp).
        Coordinated moves only. Clear with clear_stop() before moving again."""
        self.set_bit(master_kill_all_moves(axis.master))

    def stop_moves(self, axis: Axis, wait: bool = True, timeout: float = 10.0):
        """Controlled: set the master's Stop All Moves flag. The move decelerates at DEC,
        then the controller latches Kill All Moves -- call clear_stop() to move again."""
        self.set_bit(master_stop_all_moves(axis.master))
        if wait:
            self._wait_idle(axis, timeout, ignore_kill=True)

    def stop_moves(self, axis: Axis, wait: bool = True, timeout: float = 10.0):
        """Controlled stop of coordinated moves: sets the master's Stop All Moves flag
        (decelerate at DEC, then Kill All Moves latches). Call clear_stop() to move again."""
        self.set_bit(master_stop_all_moves(axis.master))
        if wait:
            self._wait_idle(axis, timeout, ignore_kill=True)

    def kill_moves(self, axis: Axis, wait: bool = True, timeout: float = 5.0):
        """Immediate stop of coordinated moves (master Kill All Moves, no decel ramp)."""
        self.set_bit(master_kill_all_moves(axis.master))
        if wait:
            self._wait_idle(axis, timeout, ignore_kill=True)

    def stop_moves(self, axis: Axis, wait: bool = True, timeout: float = 10.0):
        """Controlled stop of coordinated moves: decelerates at DEC, then latches Kill
        All Moves (clear with clear_stop()). Does not touch jog motion."""
        self.set_bit(master_stop_all_moves(axis.master))
        if wait:
            self._wait_idle(axis, timeout, ignore_kill=True)

    def clear_stop(self, *axes: Axis):
        """Clear KAMR for the axes given (pass every axis on the master) and the
        master's Kill-All-Moves flag. Required before moving again after stop()."""
        for a in axes:
            self.clr_bit(axis_flag(a.number, AxisBit.KILL_ALL_MOTION_REQUEST))
        for m in sorted({a.master for a in axes}):
            self.clr_bit(master_kill_all_moves(m))

    def send_ascii(self, text: str):
        """Fire-and-forget ASCII command, padded to 4 bytes as port 5006 requires."""
        with self._lock:
            self._send(P.pad4(text.encode("ascii")))

    def kill_all_motion(self):   # CTRL-X: stop all axes, halt programs, set KAMR on all axes
        self.send_ascii("\x18")

    def clear_all_kills(self):   # CTRL-Y
        self.send_ascii("\x19")

    def kill_all_and_disable(self):  # CTRL-Z: CTRL-X + drives off
        self.send_ascii("\x1a")

    # --------------------------------------------------------------- motion
    def move(self, axis: Axis, pos: float, relative: bool = True, vel: Optional[float] = None,
             acc: Optional[float] = None, var_type: str = "ieee32", wait: bool = False,
             timeout: float = 60.0, clear_kill: bool = False):
        self.move_axes({axis: pos}, relative=relative, vel=vel, acc=acc, var_type=var_type,
                       wait=wait, timeout=timeout, clear_kill=clear_kill)

    def move_axes(self, targets: Mapping[Axis, float], relative: bool = True, vel: Optional[float] = None,
                  acc: Optional[float] = None, var_type: str = "ieee32", wait: bool = False,
                  timeout: float = 60.0, clear_kill: bool = False):
        """Coordinated linear move; all axes must share one master."""
        axes = list(targets)
        masters = {a.master for a in axes}
        if len(masters) != 1:
            raise ValueError("all axes in one move must be on the same master")
        if any(self.is_stopped(a) for a in axes):
            if not clear_kill:
                raise ACRMotionBlocked("a stop/kill is latched; call clear_stop() or pass clear_kill=True")
            self.clear_stop(*axes)
        start = {a.number: self.get_position_counts(a) for a in axes} if wait else {}
        data = P.encode_move({a.slave: v for a, v in targets.items()}, relative=relative,
                             var_type=var_type, vel=vel, acc=acc, master=masters.pop())
        with self._lock:
            self._send(data)
        if wait:
            deadline = time.monotonic() + timeout
            for a in axes:
                expected = None
                if a.ppu and P.norm_type(var_type) == P.IEEE32:
                    delta = targets[a] * a.ppu
                    expected = start[a.number] + delta if relative else delta
                self.wait_move_complete(a, timeout=max(0.1, deadline - time.monotonic()),
                                        expected_counts=expected)

    def _busy(self, axis: Axis) -> bool:
        return self.is_moving(axis)

    def _wait_idle(self, axis: Axis, timeout: float, settle_polls: int = 3, poll: float = 0.02,
                   ignore_kill: bool = False):
        end = time.monotonic() + timeout
        clear = 0
        while True:
            if not ignore_kill and self.is_stopped(axis):
                raise ACRMotionBlocked("motion was killed (limit, drive fault, following error or stop)")
            clear = 0 if self._busy(axis) else clear + 1
            if clear >= settle_polls:
                return
            if time.monotonic() >= end:
                raise ACRTimeout(f"axis {axis.number} still moving after {timeout}s")
            time.sleep(poll)

    def wait_move_complete(self, axis: Axis, timeout: float = 60.0, start_timeout: float = 0.5,
                           expected_counts: Optional[float] = None, poll: float = 0.02):
        """Block until the axis is idle.

        Two phases, because a move starts asynchronously: polling the busy bit
        straight after sending can read 'idle' before the controller has begun
        and return early. Phase 1 waits for motion to be seen; if it never is,
        success is only reported if the axis is already at expected_counts.
        Phase 2 needs several consecutive idle reads before returning.
        Raises ACRMotionBlocked if a kill latches while waiting."""
        t0 = time.monotonic()
        while not self._busy(axis):
            if time.monotonic() - t0 >= start_timeout:
                tol = axis.in_position_tol_units * axis.ppu if axis.ppu else axis.in_position_tol_counts
                if expected_counts is not None and abs(self.get_position_counts(axis) - expected_counts) <= tol:
                    return
                if self.is_stopped(axis):
                    raise ACRMotionBlocked("move refused: kill flag is set")
                raise ACRMotionNotStarted("axis never reported motion and is not at the target")
            time.sleep(poll)
        self._wait_idle(axis, timeout - (time.monotonic() - t0), poll=poll)

    def wait_jog_complete(self, axis: Axis, timeout: float = 60.0, poll: float = 0.02):
        """Wait on the Jog Active flag only (for jogs started by program/ASCII)."""
        bit = axis_flag(axis.number, AxisBit.JOG_ACTIVE)
        self.wait_for_bit(bit, False, timeout, poll)
