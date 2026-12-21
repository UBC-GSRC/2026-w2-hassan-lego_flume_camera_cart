"""Hardware check -- run once against your controller.
    python -m acr_binary.selftest 192.168.0.50 0 [ppu] [--move 1.0]
Read-only unless --move is given. Compare the printed bits with ACR-View's
Status Panels > Bit Status while jogging the cart by hand."""
import sys, time
from acr_binary import Axis, Controller, BinaryCommunication
from acr_binary.addresses import AxisBit, axis_flag, master_kill_all_moves

ip, n = sys.argv[1], int(sys.argv[2])
ppu = float(sys.argv[3]) if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else None
ax = Axis(n, f"axis{n}", ppu=ppu)
with BinaryCommunication() as c:
    c.connect(Controller(ip))
    from acr_binary.addresses import axis_param, AxisParam, master_in_motion
    pidx = axis_param(n, AxisParam.ACTUAL_POSITION)
    print(f"P{pidx} read as LONG  :", c.get_parameter(pidx, "long"))
    print(f"P{pidx} read as IEEE32:", c.get_parameter(pidx, "ieee32"))
    print("  -> push the cart by hand and rerun. Use whichever reading tracks sensibly:\n"
          "     Axis(..., position_var_type='long' | 'ieee32')")
    print("master IN MOTION  (bit %d) =" % master_in_motion(ax.master), int(c.read_bit(master_in_motion(ax.master))))
    for name in ("DRIVE_ENABLE", "KILL_ALL_MOTION_REQUEST", "FOUND_HOME", "JOG_ACTIVE"):
        b = axis_flag(n, getattr(AxisBit, name))
        print(f"{name:26s} bit {b:5d} = {int(c.read_bit(b))}")
    print("master kill-all-moves      =", int(c.read_bit(master_kill_all_moves(ax.master))))
    if "--move" in sys.argv:
        d = float(sys.argv[sys.argv.index("--move") + 1])
        p0 = c.get_position_counts(ax); t = time.time()
        c.move(ax, d, relative=True, wait=True, timeout=60)
        print(f"moved {c.get_position_counts(ax) - p0} counts in {time.time()-t:.2f}s")
