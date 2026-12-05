#!/usr/bin/env python3
"""Brake stepper angle tester with timestamped CSV logging.
(no dependencies, Linux SocketCAN)

What it does
  * Sends the brake setpoint frame  0x410 [0x41, float32 LE]  for the angle you
    type (refuses anything outside --min-deg/--max-deg).
  * Logs to ONE csv, every row with a timestamp:
      enc      every Briter brake-encoder frame (0x013)  -> angle in deg + raw
      cmd      every setpoint this script sends          -> angle, setpoint, steps
      settled  summary after each move                   -> final encoder angle
      stepper  every frame the steppers board sends (0x407): heartbeat 01 42,
               fault 02/42 ...  (the board does NOT report its position)
      mark     notes you add with:  mark <text>

Angle convention
  You type an angle; the script converts it to the firmware setpoint:
    motor_angle = angle * RATIO ,  setpoint = motor_angle / 103.13 deg
  (firmware: setpoint 1.0 -> 1.8 rad, gear_reduction = 1.0, 1.8 deg/step, open
  loop).  Default RATIO = 1 -> you type the MOTOR SHAFT angle.  Use --ratio 50
  to type degrees at the output of the 50:1 reducer.
  The firmware counts steps from power-up, so 0 is where the motor was when the
  board booted, not an absolute position.  exp_steps is only what the firmware
  should count (it stops within 3 steps of the target).

Examples
  ./brake_test.py                            # interactive, can2, 0..360 deg
  ./brake_test.py --max-deg 90               # tighter limit
  ./brake_test.py --seq 0,90,180,0 --dwell 2 # run a list once
  ./brake_test.py --ratio 50 --max-deg 10    # degrees at the reducer output
  ./brake_test.py -o run1.csv                # choose the log name

Commands: <angle> | e | zero-enc | mark <text> | q

NOTE: stop anything else that publishes brake setpoints (sdv_can_node while
throttle messages flow) or it will overwrite your commands with 0.
"""
import argparse
import csv
import datetime
import fcntl
import math
import socket
import struct
import sys
import threading
import time

CMD_ID = 0x410            # Jetson -> steppers
MSG_BRAKE = 0x41          # stepper 1 (brake) setpoint, float32 LE
BRITER_ID = 0x013         # Briter brake encoder
STEPPER_ID = 0x407        # steppers board heartbeat / fault
FW_RAD_PER_UNIT = 1.8     # firmware: setpoint 1.0 -> 1.8 rad
DEG_PER_UNIT = math.degrees(FW_RAD_PER_UNIT)    # 103.13 motor deg per 1.0
STEP_DEG = 1.8
FRAME = "=IB3x8s"
SIOCGSTAMP = 0x8906       # kernel receive timestamp of the last frame

COLS = ["t_unix", "t_iso", "t_rel_s", "src", "enc_deg", "enc_raw",
        "cmd_deg", "motor_deg", "setpoint", "exp_steps", "info"]


class Can:
    def __init__(self, iface):
        self.s = socket.socket(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        flt = struct.pack("=IIII", BRITER_ID, 0x7FF, STEPPER_ID, 0x7FF)
        self.s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, flt)
        self.s.bind((iface,))
        self.s.settimeout(0.2)

    def send(self, can_id, payload):
        self.s.send(struct.pack(FRAME, can_id, len(payload),
                                payload.ljust(8, b"\0")))

    def recv(self):
        """-> (timestamp, id, data) or None on timeout."""
        try:
            raw = self.s.recv(16)
        except socket.timeout:
            return None
        try:        # time the kernel received it (more exact than time.time())
            sec, usec = struct.unpack("=qq", fcntl.ioctl(
                self.s, SIOCGSTAMP, b"\0" * 16))
            ts = sec + usec / 1e6
        except OSError:
            ts = time.time()
        can_id, dlc, data = struct.unpack(FRAME, raw)
        return ts, can_id & 0x1FFFFFFF, data[:dlc]


class Log:
    def __init__(self, path):
        self.t0 = time.time()
        self.f = open(path, "w", newline="")
        self.w = csv.writer(self.f)
        self.w.writerow(COLS)
        self.lock = threading.Lock()

    def row(self, t, src, enc_deg="", enc_raw="", cmd_deg="", motor_deg="",
            setpoint="", exp_steps="", info=""):
        iso = datetime.datetime.fromtimestamp(t).isoformat(timespec="milliseconds")
        with self.lock:
            self.w.writerow([f"{t:.6f}", iso, f"{t - self.t0:.3f}", src,
                             enc_deg, enc_raw, cmd_deg, motor_deg, setpoint,
                             exp_steps, info])
            self.f.flush()

    def close(self):
        with self.lock:
            self.f.close()


class Reader(threading.Thread):
    """Background reader: logs encoder + stepper-board frames, keeps latest."""

    def __init__(self, can, log):
        super().__init__(daemon=True)
        self.can, self.log = can, log
        self.deg = None
        self.t = 0.0
        self.go = True

    def handle(self, ts, cid, d):
        if cid == BRITER_ID and len(d) == 7 and d[:3] == b"\x07\x13\x01":
            # 07 13 01 <u32 LE>, same decode as the firmware / briter_rad.sh
            raw = int.from_bytes(d[3:7], "little")
            deg = math.degrees((raw - 49152) / 1024 * 2 * math.pi)
            self.deg, self.t = deg, ts
            self.log.row(ts, "enc", enc_deg=f"{deg:.3f}", enc_raw=raw)
        elif cid == STEPPER_ID:
            fault = len(d) > 0 and d[0] in (0x02, 0x42)
            self.log.row(ts, "stepper", info=("FAULT " if fault else "")
                         + d.hex())
            if fault:
                print(f"\n  !! steppers board fault frame: {d.hex()}")

    def run(self):
        while self.go:
            r = self.can.recv()
            if r:
                self.handle(*r)


def setpoint_from_angle(angle_deg, ratio):
    return angle_deg * ratio / DEG_PER_UNIT


def send_setpoint(can, log, value, angle=None, ratio=1.0, src="cmd", info=""):
    t = time.time()
    can.send(CMD_ID, bytes([MSG_BRAKE]) + struct.pack("<f", value))
    motor = value * DEG_PER_UNIT
    log.row(t, src,
            cmd_deg="" if angle is None else f"{angle:g}",
            motor_deg=f"{motor:.3f}", setpoint=f"{value:.6f}",
            exp_steps=round(motor / STEP_DEG), info=info)
    return t


def wait_settle(rd, timeout, tol=0.3, window=0.5):
    """Wait until the encoder moves less than tol deg over `window` s."""
    t_start = time.time()
    ref, t_ref = rd.deg, time.time()
    while time.time() - t_start < timeout:
        time.sleep(0.05)
        if rd.deg is None or time.time() - rd.t > 1.0:
            continue
        if ref is None or abs(rd.deg - ref) > tol:
            ref, t_ref = rd.deg, time.time()
        elif time.time() - t_ref >= window:
            return True, time.time() - t_start
    return False, time.time() - t_start


def move(can, log, rd, angle, args):
    if not (args.min_deg <= angle <= args.max_deg):      # also rejects nan/inf
        print(f"  refused: {angle:g} deg is outside "
              f"[{args.min_deg:g}, {args.max_deg:g}]")
        return False
    v = setpoint_from_angle(angle, args.ratio)
    motor = angle * args.ratio
    before = rd.deg if rd.deg is not None and time.time() - rd.t < 1.0 else None
    print(f"  -> {angle:g} deg (motor {motor:g} deg, ~{round(motor / STEP_DEG)}"
          f" steps, setpoint {v:.4f})")
    t_cmd = send_setpoint(can, log, v, angle, args.ratio)
    settled, dt = wait_settle(rd, args.settle)
    t_end = time.time()
    if rd.deg is None or t_end - rd.t > 1.0:
        print("  encoder: no recent 0x013 frames")
        log.row(t_end, "settled", cmd_deg=f"{angle:g}", info="no encoder data")
    else:
        moved = "" if before is None else f", moved {rd.deg - before:+.2f}"
        print(f"  encoder: {rd.deg:+.2f} deg{moved}"
              f"{f', settled in {dt:.2f} s' if settled else '  (still moving / timed out)'}")
        log.row(t_end, "settled", enc_deg=f"{rd.deg:.3f}",
                cmd_deg=f"{angle:g}",
                info=f"settled={settled} wait_s={t_end - t_cmd:.2f}"
                     + ("" if before is None else f" moved_deg={rd.deg - before:.3f}"))
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("iface", nargs="?", default="can2")
    p.add_argument("--min-deg", type=float, default=0.0)
    p.add_argument("--max-deg", type=float, default=360.0)
    p.add_argument("--ratio", type=float, default=1.0,
                   help="motor degrees per typed degree (50 for the output "
                        "of the 50:1 reducer)")
    p.add_argument("--settle", type=float, default=3.0,
                   help="max seconds to wait for the encoder to stop")
    p.add_argument("--seq", help="comma separated angles to run once, then exit")
    p.add_argument("--dwell", type=float, default=1.0,
                   help="pause between --seq angles")
    p.add_argument("-o", "--out",
                   default=time.strftime("brake_log_%Y%m%d_%H%M%S.csv"),
                   help="csv log file (default brake_log_<date>.csv)")
    p.add_argument("--no-park", action="store_true",
                   help="do not send 0 on exit")
    args = p.parse_args()

    can = Can(args.iface)
    log = Log(args.out)
    rd = Reader(can, log)
    rd.start()
    time.sleep(0.3)

    print(f"{args.iface}: limits [{args.min_deg:g}, {args.max_deg:g}] deg, "
          f"ratio {args.ratio:g}, logging to {args.out}")
    print("Commands: <angle> | e (encoder) | zero-enc | mark <text> | q")
    log.row(time.time(), "mark", info=f"start limits=[{args.min_deg:g},"
            f"{args.max_deg:g}] ratio={args.ratio:g}")
    try:
        if args.seq:
            for a in args.seq.split(","):
                if not move(can, log, rd, float(a), args):
                    break
                time.sleep(args.dwell)
        else:
            while True:
                try:
                    line = input("angle> ").strip()
                except EOFError:
                    break
                low = line.lower()
                if not line:
                    continue
                if low in ("q", "quit", "exit"):
                    break
                if low == "e":
                    print("  encoder:", "n/a" if rd.deg is None
                          else f"{rd.deg:+.2f} deg")
                    continue
                if low.startswith("mark"):
                    log.row(time.time(), "mark", info=line[4:].strip())
                    print("  mark logged")
                    continue
                if low == "zero-enc":   # same as the zero_braking service
                    log.row(time.time(), "mark", info="zero-enc sent")
                    can.send(BRITER_ID, bytes([0x04, 0x13, 0x0C, 0x01]))
                    time.sleep(0.05)
                    can.send(BRITER_ID, bytes([0x04, 0x13, 0x04, 0xAA]))
                    print("  encoder midpoint reset sent")
                    continue
                try:
                    angle = float(line)
                except ValueError:
                    print("  not a number")
                    continue
                move(can, log, rd, angle, args)
    except KeyboardInterrupt:
        print()
    finally:
        if not args.no_park:
            send_setpoint(can, log, 0.0, 0.0, args.ratio, info="park on exit")
            print("parked: setpoint 0 sent")
        time.sleep(0.2)
        rd.go = False
        rd.join(timeout=1.0)        # make sure no frame is written after close
        log.row(time.time(), "mark", info="end")
        log.close()
        print(f"log saved: {args.out}")


if __name__ == "__main__":
    sys.exit(main())
