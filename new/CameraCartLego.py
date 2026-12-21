"""
Description: CameraCartLego -- the camera cart on the Lego flume, built on the acr_binary package.

Coordinates: 0 mm is the feeder (upstream) boundary and the cart moves in the NEGATIVE
direction towards the outlet. Travel range is DOWNSTREAM_LIMIT_MM .. UPSTREAM_LIMIT_MM.

Hardware chain: PC --USB--> ESP32 bridge ~~wireless~~> ESP32 on the cart --> camera relays
and URM14 ultrasonic sensors. The PC-side ESP32 is driven by ESP32DataBridgeController.
"""
import sys
import time
from typing import List, Optional

from acr_binary import Axis, Controller, BinaryCommunication

try:
    from data_bridge_controller.ESP32DataBridgeController import ESP32DataBridgeController, BridgeError
except ImportError:                                   # flat file next to the scripts
    from ESP32DataBridgeController import ESP32DataBridgeController, BridgeError

from URM14 import URM14

CART_IP = '192.168.100.21'
ESP32_PORT = "COM7" if sys.platform.startswith("win") else "/dev/ttyACM0"   # edit to match your PC

ENCODER_MM_PER_COUNT = 0.000471238   # rounded fallback only; the real PPU is read from the controller
UPSTREAM_LIMIT_MM = 0                # feeder boundary
DOWNSTREAM_LIMIT_MM = -13600         # outlet boundary (move_cart.py, jog_absolute docstring, bedscan)
LIMIT_TOLERANCE_MM = 1.0
TIME_PARAM = 6916                    # controller timestamp parameter used by get_position()


def scan_locations(end_mm: int, step_mm: int, start_mm: int = 0) -> List[int]:
    """Absolute stop positions from start to end (inclusive), stepping toward `end`
    whichever way that is. The sign of step_mm is ignored."""
    step = abs(int(step_mm))
    if step == 0:
        raise ValueError("step must be non-zero")
    if end_mm < start_mm:
        step = -step
    locations = list(range(int(start_mm), int(end_mm), step))
    if not locations or locations[-1] != end_mm:
        locations.append(int(end_mm))
    return locations


class CameraCartLego:
    def __init__(self, ip=CART_IP, esp32_port=ESP32_PORT, port=5006,
                 velocity_mm_s=None, acceleration_mm_s2=None):
        self.cartController = Controller(ip, port=port)
        self.cartAxle = Axis(0, "cart", ppu=1 / ENCODER_MM_PER_COUNT)
        self.com = BinaryCommunication()
        self.path_images = None
        self.velocity_mm_s = velocity_mm_s              # None -> controller's own VEL
        self.acceleration_mm_s2 = acceleration_mm_s2    # None -> controller's own ACC
        self.distance_sensors: List[URM14] = []
        self.esp32 = None

        self.com.connect(self.cartController)
        try:
            self._load_ppu()
            self.com.enable_drive(self.cartAxle)        # raises ACRDriveError on fault; clears stale stops
            self.homed = self.get_home_successful()
            print(f"Already homed: {self.homed}")
            self.esp32 = ESP32DataBridgeController(esp32_port)
        except BaseException:
            self.close()
            raise

    def _load_ppu(self):
        ppu = self.com.read_ppu(self.cartAxle)
        fallback = self.cartAxle.ppu
        if ppu and 0.95 < abs(ppu / fallback) < 1.05:
            self.cartAxle.ppu = ppu
            print(f"Controller PPU: {ppu:.4f} counts/mm")
        else:
            print(f"WARNING: unexpected PPU {ppu!r} from controller; using {fallback:.4f} counts/mm. "
                  "Positions may be slightly off.")

    # ---- sensors / cameras ---------------------------------------------------
    def add_urm14(self, urm14: URM14):
        self.distance_sensors.append(urm14)

    def get_distance(self, sensor_id: int) -> Optional[float]:
        """Sensor-to-surface distance in mm, or None if the reading was invalid/timed out."""
        try:
            d = self.esp32.get_distance(sensor_id)
        except BridgeError as e:
            print(f"ESP32 error on sensor {sensor_id}: {e}")
            return None
        return None if d < 0 else d                     # bridge returns -1 for 'no echo'

    def read_all_urm14(self):
        ids = [u.sensor_id for u in self.distance_sensors]
        return ids, [self.get_distance(i) for i in ids]

    def get_water_level(self, sensor_id=1, z_offset_mm=0.0) -> Optional[float]:
        """Surface height in mm above the bed, or None if the reading was invalid.
        (The old version returned z_offset + 1 on a bad reading, which looked like data.)"""
        d = self.get_distance(sensor_id)
        return None if d is None else round(z_offset_mm - d, 1)

    def capture_images_wireless(self) -> bool:
        """Fire all camera relays; True if the cart's ESP32 confirmed the trigger."""
        return self.esp32.trigger_camera()

    # ---- status -----------------------------------------------------------------
    def get_home_successful(self):
        return self.com.is_homed(self.cartAxle)

    def get_home_status(self):
        return self.get_home_successful()               # (old version was an unimplemented stub)

    def get_moving_status(self):
        return self.com.is_moving(self.cartAxle)

    def get_position(self):
        """(controller_time, position in mm). Negative = downstream of the feeder boundary."""
        position_mm = round(self.com.get_position(self.cartAxle), 2)
        query_time = self.com.get_parameter(TIME_PARAM, "ieee32")
        return (query_time, position_mm)

    # ---- motion -----------------------------------------------------------------
    def _check_target(self, target_mm):
        if self.get_home_successful() and not (
                DOWNSTREAM_LIMIT_MM - LIMIT_TOLERANCE_MM <= target_mm <= UPSTREAM_LIMIT_MM + LIMIT_TOLERANCE_MM):
            raise ValueError(f"Target {target_mm:.1f} mm is outside "
                             f"{DOWNSTREAM_LIMIT_MM}..{UPSTREAM_LIMIT_MM} mm")

    def jog_relative(self, distance_mm: float, downstream=True, blocking=True, timeout_s=300):
        """Move `distance_mm` (>= 0) downstream (negative direction) or upstream."""
        if distance_mm < 0:
            raise ValueError("distance_mm must be >= 0; choose the direction with downstream=True/False")
        delta = -distance_mm if downstream else distance_mm
        self._check_target(self.com.get_position(self.cartAxle) + delta)
        self.com.move(self.cartAxle, delta, relative=True,
                      vel=self.velocity_mm_s, acc=self.acceleration_mm_s2,
                      wait=blocking, timeout=timeout_s)

    def jog_absolute(self, value: float, blocking=True, timeout_s=300):
        """value: range is [-13600, 0]. Downstream is negative; 0 is furthest upstream."""
        if not self.get_home_successful():
            raise Exception("The cart has NOT been homed. Do not use absolute reference frame without "
                            "successfully homing to ensure an expected coordinate system. \n Go into ACR-VIEW "
                            "and move the cart home. After, open 'Terminal Emulator'. Send the commands in "
                            "order without the commas: PROG0, REN, RES X1")
        self._check_target(value)
        self.com.move(self.cartAxle, value, relative=False,
                      vel=self.velocity_mm_s, acc=self.acceleration_mm_s2,
                      wait=blocking, timeout=timeout_s)

    def stop_all_motions(self):
        """Controlled stop (decelerates at DEC). Motion stays blocked until reset_kill()."""
        print("Stopping all motions.")
        self.com.stop_moves(self.cartAxle)

    def kill_all_motions(self):
        """Kill-All-Motion-Request. Motion stays blocked until reset_kill()."""
        print("Killing all motions.")
        self.com.stop(self.cartAxle)

    def halt(self):
        """Best-effort stop for error handlers: controlled stop, falling back to kill."""
        try:
            self.stop_all_motions()
        except Exception as e:
            print(f"Controlled stop failed ({e}); killing motion.")
            self.kill_all_motions()

    def reset_kill(self):
        self.com.clear_stop(self.cartAxle)

    # ---- misc -------------------------------------------------------------------
    def set_images_path(self, path):
        self.path_images = path
        print(f"Images will save in {self.path_images}")

    def close(self):
        if self.esp32 is not None:
            try:
                self.esp32.close()
            except Exception:
                pass
            self.esp32 = None
        self.com.disconnect()

    def __enter__(self): return self
    def __exit__(self, *exc): self.close()


def main():
    with CameraCartLego() as cc:
        t1, p1 = cc.get_position()
        print(f'Time:{t1} Position:{p1}')
        time.sleep(2)
        t2, p2 = cc.get_position()
        print(f'Time:{t2 - t1} Position:{p2}')


if __name__ == "__main__":
    main()
