#!/usr/bin/env bash
# Print every Briter (CAN ID 0x13) position frame in radians.
# Usage: ./briter_rad.sh [interface]     (default can2)
IF=${1:-can2}
candump -L "$IF,013:7FF" | awk '
function hex(s,   i,c,n) {             # portable hex -> number (works in mawk)
  n = 0
  for (i = 1; i <= length(s); i++) {
    c = index("0123456789ABCDEF", toupper(substr(s, i, 1))) - 1
    n = n * 16 + c
  }
  return n
}
{
  ts = $1; gsub(/[()]/, "", ts)
  split($3, a, "#"); d = a[2]
  if (length(d) == 14 && substr(d,1,6) == "071301") {
    raw = hex(substr(d,13,2) substr(d,11,2) substr(d,9,2) substr(d,7,2))  # little-endian -> number
    rad = (raw - 49152) / 1024 * 2 * 3.14159265358979
    printf "%s  raw=%d  %+.4f rad  %+.2f deg\n", ts, raw, rad, rad * 180 / 3.14159265358979
  } else {
    printf "%s  other 0x13 frame: %s\n", ts, d
  }
}'

