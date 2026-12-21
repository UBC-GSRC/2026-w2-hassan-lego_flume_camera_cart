"""Run: python -m unittest acr_binary.test_acr_binary -v
Protocol tests use byte examples printed in the ACR Programmer's Guide.
Client tests use a simulated controller (junk ASCII echo, 1-byte fragmentation,
kill-flag behaviour) -- they prove the framing/wait logic, NOT your hardware."""
import socket, struct, threading, time, unittest

from acr_binary import Axis, Controller, BinaryCommunication, protocol as P
from acr_binary import ACRMotionBlocked, ACRMotionNotStarted
from acr_binary.addresses import AxisBit, AxisParam, axis_flag, axis_param, master_kill_all_moves

PPU = 1000.0


class TestProtocol(unittest.TestCase):
    def test_guide_vectors(self):
        self.assertEqual(P.encode_get_param(12288, "long"), bytes.fromhex("00880030"))   # p.104
        self.assertEqual(P.encode_set_bit(520), bytes.fromhex("1c080200"))                # p.121
        self.assertEqual(P.encode_clr_bit(32), bytes.fromhex("1d200000"))
        self.assertEqual(P.encode_group_request(0x30, 2, 0x2C), bytes.fromhex("0030022c"))  # p.103
        self.assertEqual(P.mask_positions(0x2C), [2, 3, 5])

    def test_values_and_signs(self):
        self.assertEqual(P.decode_value(struct.pack("<i", -1500), "long"), -1500)
        self.assertEqual(P.decode_value(b"\xff\xff\xff\xff", "long", unsigned=True), 2**32 - 1)
        self.assertEqual(P.encode_set_param(100, -5, "long"), bytes.fromhex("00896400") + struct.pack("<i", -5))
        self.assertAlmostEqual(P.decode_value(P.encode_value(1.5, "ieee32"), "ieee32"), 1.5)

    def test_move_matches_old_library_defaults(self):
        m = P.encode_move({0: 10.0}, relative=True, master=0)
        self.assertEqual(m[0], 0x04); self.assertEqual(m[3], 0x01); self.assertEqual(m[4], 0x05)
        self.assertEqual(m[5:8], b"\0\0\0"); self.assertEqual(m[8:], struct.pack("<f", 10.0))

    def test_move_vel_acc_fields_present(self):
        m = P.encode_move({0: -2.0}, relative=False, vel=5.0, acc=20.0)
        self.assertEqual(m[1] & 0x30, 0x30)
        self.assertEqual(m[8:], struct.pack("<fff", 5.0, 20.0, -2.0))   # VEL, ACC, target
        self.assertEqual(m[4] & 1, 0)                                    # absolute


class FakeController:
    """Understands 4-byte-packet framing for get/set param, group, set/clr bit, move."""
    def __init__(self):
        self.flags, self.params, self.positions = set(), {}, {0: 0, 1: 0}
        self.srv = socket.socket(); self.srv.bind(("127.0.0.1", 0)); self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.frag = True
        threading.Thread(target=self._serve, daemon=True).start()

    def _word(self, idx):
        base = (idx - 4096) * 32
        return sum(1 << i for i in range(32) if base + i in self.flags)

    def _out(self, c, data):
        for i in range(len(data)):
            c.sendall(data[i:i + 1] if self.frag else data[i:]); time.sleep(0.001)
            if not self.frag: break

    def _rd(self, c, n):
        b = b""
        while len(b) < n:
            ch = c.recv(n - len(b))
            if not ch: raise EOFError
            b += ch
        return b

    def _serve(self):
        c, _ = self.srv.accept()
        c.sendall(b"P00>\r\n")                                   # junk the client must skip
        try:
            while True:
                p = self._rd(c, 4)
                if p[0] == 0x1C: self.flags.add(p[1] | p[2] << 8)
                elif p[0] == 0x1D: self.flags.discard(p[1] | p[2] << 8)
                elif p[0] == 0x00 and p[1] in (0x88, 0x8A):
                    idx = p[2] | p[3] << 8
                    val = self._word(idx) if 4096 <= idx < 4096 + 600 else self._param(idx)
                    self._out(c, b"junk\r\n" + p + struct.pack("<I", val & 0xFFFFFFFF))
                elif p[0] == 0x00 and p[1] in (0x89, 0x8B):
                    self.params[p[2] | p[3] << 8] = self._rd(c, 4)
                elif p[0] == 0x00 and p[1] == 0x30:
                    out = p
                    for i in range(8):
                        if p[3] >> i & 1: out += struct.pack("<i", self.positions.get(i, 0))
                    self._out(c, out)
                elif p[0] == 0x04: self._move(c, p)
        except (EOFError, OSError):
            pass

    def _param(self, idx):
        if idx in self.params: return int.from_bytes(self.params[idx], 'little')
        for ax in (0, 1):
            if idx == 12288 + 256 * ax + 2: return self.positions[ax] & 0xFFFFFFFF
        return 0

    def _move(self, c, p):
        c0, c1, c2 = p[1], p[2], p[3]
        rest = self._rd(c, 4); c3 = rest[0]
        n = bool(c0 & 0x10) + bool(c0 & 0x20) + bin(c2).count("1")
        data = self._rd(c, 4 * n); off = 4 * (bool(c0 & 0x10) + bool(c0 & 0x20))
        for slave in range(8):
            if c2 >> slave & 1:
                v = struct.unpack("<f", data[off:off + 4])[0]; off += 4
                kamr = axis_flag(slave, AxisBit.KILL_ALL_MOTION_REQUEST)
                if kamr in self.flags: continue                  # refused while killed
                tgt = int(v * PPU) + (self.positions[slave] if c3 & 1 else 0)
                bit = 516   # master 0 IN MOTION
                time.sleep(0.05); self.flags.add(bit)
                def fin(s=slave, t=tgt, b=bit):
                    p0 = self.positions[s]
                    for k in range(1, 11):
                        time.sleep(0.02); self.positions[s] = p0 + (t - p0) * k // 10
                    self.flags.discard(b)
                threading.Thread(target=fin, daemon=True).start()


class TestClient(unittest.TestCase):
    def setUp(self):
        self.fake = FakeController()
        self.comm = BinaryCommunication()
        self.comm.connect(Controller("127.0.0.1", port=self.fake.port, timeout=1.0, command_gap=0))
        self.x = Axis(0, "X", ppu=PPU)

    def tearDown(self): self.comm.disconnect()

    def test_negative_position_is_signed(self):
        self.fake.positions[0] = -12345
        self.assertEqual(self.comm.get_position_counts(self.x), -12345)
        self.assertAlmostEqual(self.comm.get_position(self.x), -12.345)

    def test_group_read(self):
        self.fake.positions[1] = 777
        self.assertEqual(self.comm.get_positions([self.x, Axis(1, "Y", ppu=1)]), {0: 0.0, 1: 777.0})

    def test_bit_roundtrip_all_positions(self):
        for bit in (0, 1, 7, 31, 32, 8465, 8467):
            self.comm.set_bit(bit);  time.sleep(0.02)
            self.assertTrue(self.comm.read_bit(bit), bit)
            self.comm.clr_bit(bit);  time.sleep(0.02)
            self.assertFalse(self.comm.read_bit(bit), bit)

    def test_blocking_move_returns_only_when_done(self):
        self.comm.move(self.x, 5.0, relative=True, wait=True, timeout=5)
        self.assertEqual(self.fake.positions[0], 5000)

    def test_back_to_back_moves(self):
        for _ in range(3): self.comm.move(self.x, 1.0, wait=True, timeout=5)
        self.assertEqual(self.fake.positions[0], 3000)

    def test_stop_blocks_until_cleared(self):
        self.comm.stop(self.x, wait=False); time.sleep(0.05)
        with self.assertRaises(ACRMotionBlocked): self.comm.move(self.x, 1.0)
        self.comm.move(self.x, 1.0, wait=True, clear_kill=True, timeout=5)
        self.assertEqual(self.fake.positions[0], 1000)

    def test_read_ppu(self):
        self.fake.params[12375] = struct.pack("<f", 296.09)
        self.assertAlmostEqual(self.comm.read_ppu(self.x), 296.09, places=2)

    def test_never_started_fallback_uses_mm_tolerance(self):
        self.fake.positions[0] = 100                      # 0.1 mm at 1000 counts/mm
        self.comm.wait_move_complete(self.x, start_timeout=0.1, expected_counts=300)   # within 0.5 mm: ok
        with self.assertRaises(ACRMotionNotStarted):
            self.comm.wait_move_complete(self.x, start_timeout=0.1, expected_counts=5000)

    def test_kill_and_stop_moves_latch(self):
        self.comm.kill_moves(self.x); time.sleep(0.05)
        self.assertIn(522, self.fake.flags)
        with self.assertRaises(ACRMotionBlocked): self.comm.move(self.x, 1.0)
        self.comm.clear_stop(self.x); time.sleep(0.05)
        self.assertNotIn(522, self.fake.flags)
        self.comm.stop_moves(self.x, wait=False); time.sleep(0.05)
        self.assertIn(523, self.fake.flags)

    def test_stop_and_kill_moves(self):
        self.comm.stop_moves(self.x); time.sleep(0.05)
        self.assertIn(523, self.fake.flags)
        self.comm.kill_moves(self.x); time.sleep(0.05)
        self.assertTrue(self.comm.is_stopped(self.x))
        self.comm.clear_stop(self.x); time.sleep(0.05)
        self.assertFalse(self.comm.is_stopped(self.x))

    def test_enable_drive(self):
        self.comm.enable_drive(self.x)
        self.assertTrue(self.comm.is_drive_enabled(self.x))
        self.comm.disable_drive(self.x); time.sleep(0.02)
        self.assertFalse(self.comm.is_drive_enabled(self.x))


if __name__ == "__main__":
    unittest.main()
