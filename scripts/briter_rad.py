#!/usr/bin/env python3
"""Print every Briter encoder frame (CAN ID 0x13) as radians.

Frame format (as the stepper firmware parses it):
    byte0 = 0x07 (length), byte1 = 0x13 (address), byte2 = 0x01 (read reply),
    bytes 3..6 = position, uint32 little-endian
"""
import math
import sys
import can

CHANNEL = sys.argv[1] if len(sys.argv) > 1 else "can2"
BRITER_ID = 0x13
MIDPOINT = 49152          # firmware subtracts this so 0 = after "set midpoint"
COUNTS_PER_RAD_TURN = 1024.0   # firmware: raw / 1024 * 2*pi

bus = can.Bus(channel=CHANNEL, interface="socketcan",
              can_filters=[{"can_id": BRITER_ID, "can_mask": 0x7FF}])

last_t = None
try:
    for msg in bus:
        d = msg.data
        if len(d) == 7 and d[0] == 0x07 and d[1] == BRITER_ID and d[2] == 0x01:
            raw = int.from_bytes(d[3:7], "little")
            rad = (raw - MIDPOINT) / COUNTS_PER_RAD_TURN * 2.0 * math.pi
            dt = "" if last_t is None else f"  dt={(msg.timestamp - last_t)*1000:6.1f} ms"
            last_t = msg.timestamp
            print(f"{msg.timestamp:.3f}  raw={raw:10d}  {rad:+9.4f} rad  "
                  f"{math.degrees(rad):+8.2f} deg{dt}")
        else:
            print(f"{msg.timestamp:.3f}  other 0x13 frame: {d.hex(' ')}")
except KeyboardInterrupt:
    pass
