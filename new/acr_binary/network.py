from dataclasses import dataclass
from typing import Optional

from .addresses import MAX_AXES


@dataclass
class Controller:
    ip: str
    port: int = 5006            # managed ASCII+binary port (spec: 5002 is ASCII-only)
    timeout: float = 1.0        # seconds to wait for a reply
    command_gap: float = 0.02   # pause after every send (0 to disable)


@dataclass(eq=False)   # identity hash so Axis can be a dict key
class Axis:
    number: int
    name: str = ""
    ppu: Optional[float] = None         # pulses per programming unit (needed for unit conversion)
    master: int = 0                     # master this axis is ATTACHed to
    slave: Optional[int] = None         # slave slot on that master (defaults to axis number)
    in_position_tol_units: float = 0.5   # used when ppu is known (e.g. 0.5 mm)
    in_position_tol_counts: int = 10     # used when ppu is unknown
    position_var_type: str = "long"   # how P(12288+256n+2) is requested; see selftest

    def __post_init__(self):
        if not 0 <= self.number < MAX_AXES:
            raise ValueError("axis number must be 0..15")
        if self.slave is None:
            self.slave = self.number
