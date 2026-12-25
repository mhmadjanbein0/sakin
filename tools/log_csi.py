"""Save CSI rows from the ESP32-S3 to a CSV file.

    python tools/log_csi.py                      # find the board, stop with Ctrl+C
    python tools/log_csi.py --port COM5 --seconds 60 --out walking.csv

Columns match ESP32-CSI-Tool, plus three at the end: agc_gain and fft_gain (receiver gain) and
host_time (PC clock, Unix seconds).
"""

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import serial
from serial.tools import list_ports

COLUMNS = (
    "type,role,mac,rssi,rate,sig_mode,mcs,bandwidth,smoothing,not_sounding,aggregation,stbc,"
    "fec_coding,sgi,noise_floor,ampdu_cnt,channel,secondary_channel,local_timestamp,ant,sig_len,"
    "rx_state,real_time_set,real_timestamp,len,CSI_DATA,agc_gain,fft_gain"
).split(",")

# Espressif native USB, Silicon Labs CP210x, WCH CH34x, FTDI
BOARD_VIDS = {0x303A, 0x10C4, 0x1A86, 0x0403}


def find_port():
    ports = [p for p in list_ports.comports() if p.vid in BOARD_VIDS]
    if len(ports) == 1:
        return ports[0].device
    if not ports:
        sys.exit("No ESP32 board found. Plug it in with a data USB cable, or pass --port COMx.")
    names = "\n".join(f"  {p.device}  {p.description}" for p in ports)
    sys.exit(f"Several boards found, pass one with --port:\n{names}")


def is_valid(line):
    """True for a complete CSI row; serial glitches and cut-off rows are rejected."""
    fields = line.split(",")
    if len(fields) != len(COLUMNS) or fields[0] != "CSI_DATA":
        return False
    data = fields[25]
    if not (data.startswith("[") and data.endswith("]")):
        return False
    try:
        values = [int(v) for v in data[1:-1].split()]
        reported = int(fields[24])
        int(fields[3]), int(fields[26]), int(fields[27])
    except ValueError:
        return False
    # The board prints at most `reported` bytes, always a multiple of the 128-byte LTF block
    # unless the driver reported a shorter length.
    if not values or len(values) > reported:
        return False
    return len(values) == reported or len(values) % 128 == 0


def main():
    parser = argparse.ArgumentParser(description="Save CSI rows from the ESP32-S3 to a CSV file.")
    parser.add_argument("--port", help="serial port, e.g. COM5 (default: detect)")
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--out", type=Path, help="output file (default: data/csi_<date>.csv)")
    parser.add_argument("--seconds", type=float, help="stop after this long (default: Ctrl+C)")
    args = parser.parse_args()

    out = args.out or Path("data") / f"csi_{datetime.now():%Y%m%d_%H%M%S}.csv"
    if out.exists():
        sys.exit(f"{out} already exists; choose another --out.")
    port = args.port or find_port()

    try:
        link = serial.serial_for_url(port, args.baud, timeout=0.2)
    except serial.SerialException as error:
        sys.exit(f"Cannot open {port}: {error}\nClose any other serial monitor and try again.")

    out.parent.mkdir(parents=True, exist_ok=True)
    print(f"Logging {port} to {out}. Press Ctrl+C to stop.")
    total = bad = recent = 0
    rssi = ""
    pending = b""
    start = last_report = time.monotonic()

    with link, out.open("x", encoding="ascii", newline="\n") as f:
        f.write(",".join(COLUMNS) + ",host_time\n")
        try:
            while args.seconds is None or time.monotonic() - start < args.seconds:
                pending += link.read(max(1, link.in_waiting))
                host_time = time.time()
                *lines, pending = pending.split(b"\n")
                for raw in lines:
                    line = raw.decode("ascii", errors="replace").strip()
                    if line.startswith("#"):
                        print(line)
                    elif is_valid(line):
                        f.write(f"{line},{host_time:.6f}\n")
                        rssi = line.split(",", 4)[3]
                        total += 1
                        recent += 1
                    elif line.startswith("CSI_DATA"):
                        bad += 1

                now = time.monotonic()
                if now - last_report >= 2:
                    print(f"{recent / (now - last_report):6.1f} rows/s   total {total}   "
                          f"damaged {bad}   rssi {rssi or '-'}")
                    f.flush()
                    recent, last_report = 0, now
        except KeyboardInterrupt:
            pass
        except serial.SerialException as error:
            print(f"Serial connection lost: {error}")

    print(f"Saved {total} rows to {out} ({bad} damaged rows skipped).")


if __name__ == "__main__":
    main()
