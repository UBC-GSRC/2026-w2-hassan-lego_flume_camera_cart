"""
Description: Surface-height scan with URM14 ultrasonic sensors on the Lego-flume cart.

Rapid mode records continuously while the cart drives; step mode stops at each position.
Writes surface_height_scan_YYYYMMDD-HHMMSS.csv (same columns as before) and plots the result.
"""
import csv
import threading
import time

import CameraCartLego as ccl
from acr_binary import ACRMotionBlocked
from URM14 import URM14

# X = along the flume (upstream), Y = cross-stream, Z = vertical from the flume bed
SCAN_END_MM = -13500          # absolute end of the scan; 0 is the feeder boundary
STEP_SIZE_MM = 150            # step mode only (sign ignored)
FLUME_LEN = 15290             # length of the measuring tape adhered to the flume walls
SAMPLE_PERIOD_S = 0.1         # rapid mode: pause between readings
MAX_BAD_READINGS = 10         # stop the cart after this many invalid readings / positions
POSITION_MARGIN_MM = 50       # positions beyond the travel limits by more than this are rejected


def time_elapsed(func):
    def wrapper(*args, **kwargs):
        start = time.time()
        result = func(*args, **kwargs)
        print(f"Execution time: {time.time() - start:.2f} seconds")
        return result
    return wrapper


class SurfaceHeightScanner:
    def __init__(self, cart: ccl.CameraCartLego, scan_end_mm=SCAN_END_MM, step_mm=STEP_SIZE_MM,
                 flume_length=FLUME_LEN):
        self.cart = cart
        self.scan_end_mm = scan_end_mm
        self.step_mm = step_mm
        self.flume_length = flume_length
        self.heights, self.sensor_ids = [], []
        self.upstream_positions, self.cross_stream_positions = [], []
        self.bad_readings = 0
        self.error = None                      # set to a message if the scan had to be aborted
        self._stop = threading.Event()

    # ---- recording ----------------------------------------------------------
    def _sample(self, urm14: URM14) -> bool:
        """Take one reading. Position is the midpoint of reads before and after the
        measurement, because the ESP32 round trip takes a noticeable time."""
        p0 = self.cart.get_position()[1]
        height = self.cart.get_water_level(urm14.sensor_id, urm14.offset_z_mm)
        p1 = self.cart.get_position()[1]
        pos = (p0 + p1) / 2

        lo, hi = ccl.DOWNSTREAM_LIMIT_MM - POSITION_MARGIN_MM, ccl.UPSTREAM_LIMIT_MM + POSITION_MARGIN_MM
        if height is None or not lo <= pos <= hi:
            self.bad_readings += 1
            print(f"Bad reading (height={height}, position={pos:.2f}) [{self.bad_readings}/{MAX_BAD_READINGS}]")
            if self.bad_readings > MAX_BAD_READINGS:
                self._abort("Too many invalid readings. Check the sensor/ESP32 power and rerun.")
            return False
        self.upstream_positions.append(pos)
        self.heights.append(height)
        self.sensor_ids.append(urm14.sensor_id)
        self.cross_stream_positions.append(urm14.offset_y_mm)
        print(f"Position: {pos:.2f} mm, Surface Height: {height:.2f} mm, Sensor ID: {urm14.sensor_id}")
        return True

    def _abort(self, message):
        if self.error is None:
            self.error = message
            print(message)
            self._stop.set()
            self.cart.halt()

    def record_data_constant(self):
        try:
            while not self._stop.is_set():
                for urm14 in self.cart.distance_sensors:
                    if self._stop.is_set():
                        break
                    self._sample(urm14)
                time.sleep(SAMPLE_PERIOD_S)
        except Exception as e:                  # never let the recorder die silently
            self._abort(f"Recording thread failed: {e!r}")

    # ---- procedures -----------------------------------------------------------
    def surface_height_procedure_rapid(self):
        """Drive to scan_end_mm while recording continuously. Cart must start at 0."""
        self.cart.jog_absolute(0)
        recorder = threading.Thread(target=self.record_data_constant, daemon=True)
        recorder.start()
        try:
            self.cart.jog_absolute(self.scan_end_mm, blocking=True)
        except ACRMotionBlocked:
            self._abort(self.error or "Motion was stopped before the scan finished.")
        finally:
            self._stop.set()
            recorder.join()

        if self.error is None:
            print("Surface height scan complete.")
            time.sleep(1)
            print("Returning to home position.")
            self.cart.jog_absolute(0, blocking=True)
        else:
            print("Error! Read the terminal to see how to respond. Rerun the script. If the next scan is "
                  "successful, combine the two files together to get a complete scan.")

    def surface_height_procedure_steps(self):
        """Stop at every position, measure all sensors, move on."""
        for location in ccl.scan_locations(self.scan_end_mm, self.step_mm):
            print(f"Moving to {location} mm\n")
            self.cart.jog_absolute(location, blocking=True)
            for urm14 in self.cart.distance_sensors:
                self._sample(urm14)
                if self.error:
                    return
        print("Surface height scan complete. Returning to home position.")
        self.cart.jog_absolute(0, blocking=True)

    # ---- output -----------------------------------------------------------------
    def flume_positions(self):
        """The cart's X origin is the flume inlet; the flume's origin is the outlet.
        Converts positions to the flume's origin (uses the first sensor's X offset, as before)."""
        x_off = self.cart.distance_sensors[0].offset_x_mm
        return [self.flume_length - x_off - abs(p) for p in self.upstream_positions]

    def write_csv(self):
        if not self.heights:
            print("No data to write.")
            return None
        name = f"surface_height_scan_{time.strftime('%Y%m%d-%H%M%S')}.csv"
        with open(name, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(['sensor_id', 'upstream_x_mm', 'y_mm', 'surface_height_mm'])
            w.writerows(zip(self.sensor_ids, self.flume_positions(), self.cross_stream_positions, self.heights))
        print("Wrote data to " + name)
        return name

    def graph_heights(self):
        if not self.heights:
            return
        import matplotlib.pyplot as plt
        xs = self.flume_positions()
        plt.figure(figsize=(10, 5))
        plt.ylim((-10, max(max(self.heights) + 10, 500)))
        for y in sorted(set(self.cross_stream_positions)):
            idx = [i for i, v in enumerate(self.cross_stream_positions) if v == y]
            plt.plot([xs[i] for i in idx], [self.heights[i] for i in idx], marker='o', label=y)
        plt.title('Surface Height Scan')
        plt.xlabel('Upstream Cart Position (mm)')
        plt.ylabel('Surface Height (mm)')
        plt.legend(title="Cross Stream Position (mm)")
        plt.grid()
        plt.show()


@time_elapsed
def main():
    urm14_1 = URM14(offset_x_mm=250.0, offset_y_mm=300, offset_z_mm=962, sensor_id=1)

    with ccl.CameraCartLego() as cart:
        cart.add_urm14(urm14_1)
        scanner = SurfaceHeightScanner(cart)
        try:
            # Option 1: record while driving.   Option 2: stop at each step.
            scanner.surface_height_procedure_rapid()
            # scanner.surface_height_procedure_steps()
        except BaseException:           # includes Ctrl-C
            cart.halt()
            scanner.write_csv()         # keep whatever was recorded
            raise
        scanner.write_csv()
        scanner.graph_heights()


if __name__ == "__main__":
    main()
