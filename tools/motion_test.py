"""Guided test: record yourself still, then moving, and compare the CSI.

    python tools/motion_test.py
    python tools/motion_test.py --compare data/motion_x_still.csv data/motion_x_moving.csv
"""

import argparse
import csv
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path

import numpy as np

from csi import read_amplitude
from live_plot import AXIS, BLUE, GRID, INK, INK_2, PLANE, SerialReader
from log_csi import COLUMNS, find_port
from motion import WINDOW_S, MotionDetector, movement_score

try:
    import winsound
except ImportError:
    winsound = None

COUNTDOWN_S = 8
PHASES = (
    ("still", "Get ready to keep still", "KEEP STILL", "Do not touch the phone or the board."),
    ("moving", "Get ready to move", "MOVE", "Walk back and forth between the phone and the board."),
)


# ---- comparison ----

def load(path):
    with open(path, encoding="ascii", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        sys.exit(f"{path} has no CSI rows.")
    amplitude = np.array([read_amplitude(r["sig_mode"], r["len"], r["CSI_DATA"]) for r in rows])
    times = np.array([float(r["real_timestamp"]) for r in rows])
    rssi = np.array([int(r["rssi"]) for r in rows])
    return times, amplitude, rssi


def movement_scores(times, amplitude):
    """One score per WINDOW_S, the same length the live plot uses (see motion.py).

    The first and last second are left out, while the person is reacting to the beep.
    """
    scores = []
    start = times[0] + 1
    while start + WINDOW_S <= times[-1] - 0.9:
        score = movement_score(amplitude[(times >= start) & (times < start + WINDOW_S)])
        if score is not None:
            scores.append(score)
        start += WINDOW_S
    return np.array(scores)


def check_detector(still, moving):
    """Run the live plot's detector over both recordings: calibrate on the first, then judge it."""
    detector = MotionDetector()
    labels = []
    for times, amplitude in (still, moving):
        seen = []
        for i, (stamp, packet) in enumerate(zip(times, amplitude), 1):
            detector.add(stamp, packet)
            if i % 5 == 0:
                detector.update()
                if detector.moving is not None and times[0] + 1 <= stamp <= times[-1] - 0.9:
                    seen.append(detector.moving)
        if detector.threshold is None:
            return "Automatic threshold: not set, because the still part was not quiet for 10 s."
        labels.append(seen)
    if not labels[0] or not labels[1]:
        return f"Automatic threshold: {detector.threshold:.1f}%. Too little left to check it."
    return (f"Automatic threshold: {detector.threshold:.1f}%. The label was right for "
            f"{100 - 100 * np.mean(labels[0]):.0f}% of the still time after calibration and "
            f"{100 * np.mean(labels[1]):.0f}% of the moving time.")


def compare(still_path, moving_path):
    lines, scores, recordings = [], {}, []
    for name, path in (("Still", still_path), ("Moving", moving_path)):
        times, amplitude, rssi = load(path)
        recordings.append((times, amplitude))
        score = scores[name] = movement_scores(times, amplitude)
        if len(score) < 2:
            sys.exit(f"{path} is too short to compare.")
        lines.append(f"{name:<7} movement score: median {np.median(score):.2f}%, "
                     f"range {score.min():.2f} to {score.max():.2f}%   "
                     f"({len(times)} packets, signal varies by {rssi.std():.1f} dB)")
    still, moving = scores["Still"], scores["Moving"]
    above = int((moving > still.max()).sum())
    ratio = np.median(moving) / np.median(still)
    share = above / len(moving)
    verdict = ("Movement is clearly visible" if share >= 0.9 and ratio >= 2 else
               "Movement is partly visible" if share >= 0.5 and ratio >= 1.3 else
               "Movement is not clearly visible")
    lines.append(f"{verdict}: the moving score is {ratio:.1f} times the still score, and "
                 f"{above} of {len(moving)} moving readings are above every still reading.")
    lines.append(check_detector(*recordings))
    return "\n".join(lines)


# ---- guided recording ----

class PhaseFile:
    """Looks like a file to SerialReader, but only writes while a phase is being recorded."""

    def __init__(self):
        self.lock = threading.Lock()
        self.file = None
        self.rows = 0

    def write(self, text):
        with self.lock:
            if self.file:
                self.file.write(text)
                self.rows += 1

    def start(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.file = path.open("x", encoding="ascii", newline="\n")
            self.file.write(",".join(COLUMNS) + ",host_time\n")
            self.rows = 0

    def stop(self):
        with self.lock:
            if self.file:
                self.file.close()
            self.file = None
            return self.rows


def beep(frequency, ms):
    if winsound:
        threading.Thread(target=winsound.Beep, args=(frequency, ms), daemon=True).start()


class App:
    def __init__(self, root, port, baud, seconds, stem):
        self.root, self.seconds = root, seconds
        self.paths = [stem.with_name(f"{stem.name}_{phase[0]}.csv") for phase in PHASES]
        self.rows = queue.Queue()
        self.saver = PhaseFile()
        self.message = "Starting"
        self.arrivals = []
        self.running = False
        self.result = None

        root.title("CSI motion test")
        root.configure(bg=PLANE)
        root.geometry("760x420")
        root.attributes("-topmost", True)
        self.title = tk.Label(root, bg=PLANE, fg=INK, font=("Segoe UI", 30, "bold"), wraplength=700)
        self.title.pack(pady=(40, 6))
        self.big = tk.Label(root, bg=PLANE, fg=BLUE, font=("Segoe UI", 48, "bold"))
        self.big.pack()
        self.detail = tk.Label(root, bg=PLANE, fg=INK_2, font=("Segoe UI", 13), wraplength=700)
        self.detail.pack(pady=8)
        self.button = tk.Button(root, text="Start", command=self.start, width=12, state="disabled",
                                bg=GRID, fg=INK, activebackground=AXIS, activeforeground=INK,
                                disabledforeground=INK_2, relief="flat", font=("Segoe UI", 13))
        self.button.pack(pady=8)
        self.status = tk.Label(root, bg=PLANE, fg=INK_2, font=("Segoe UI", 10))
        self.status.pack(side="bottom", pady=12)
        self.show("Motion test", "", f"Put the phone and board 1 to 3 m apart and leave them there. "
                  f"You will keep still for {seconds:g} s, then move for {seconds:g} s. "
                  "A high beep starts each part and a low beep ends it.")

        self.reader = SerialReader(self.rows, port, baud, self.saver)
        self.reader.start()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll()

    def show(self, title, big, detail):
        self.title.config(text=title)
        self.big.config(text=big)
        self.detail.config(text=detail)

    def poll(self):
        while True:
            try:
                item = self.rows.get_nowait()
            except queue.Empty:
                break
            if item[0] == "status":
                self.message = item[1]
            else:
                self.arrivals.append(item[1])
        now = time.monotonic()
        self.arrivals = [t for t in self.arrivals if now - t < 2]
        rate = len(self.arrivals) / 2
        self.status.config(text=f"{rate:.0f} packets/s" if rate else f"No CSI arriving. {self.message}")
        if not self.running and self.result is None:
            self.button.config(state="normal" if rate >= 50 else "disabled")
        self.root.after(200, self.poll)

    def start(self):
        self.running = True
        self.button.config(state="disabled")
        self.countdown(0, COUNTDOWN_S)

    def countdown(self, phase, left):
        if left:
            self.show(PHASES[phase][1], str(left), PHASES[phase][3])
            self.root.after(1000, self.countdown, phase, left - 1)
            return
        beep(1400, 400)
        self.saver.start(self.paths[phase])
        self.record(phase, time.monotonic() + self.seconds)

    def record(self, phase, end):
        left = end - time.monotonic()
        if left > 0:
            self.show(PHASES[phase][2], f"{left:.0f}", PHASES[phase][3])
            self.root.after(100, self.record, phase, end)
            return
        rows = self.saver.stop()
        beep(600, 400)
        if rows < self.seconds * 50:
            self.finish("Too few packets", f"Only {rows} arrived in this part. Check the hotspot and "
                        "run the test again.")
        elif phase + 1 < len(PHASES):
            self.countdown(phase + 1, COUNTDOWN_S)
        else:
            self.finish("Done", compare(*self.paths))

    def finish(self, title, text):
        self.running = False
        self.result = text
        print(f"{title}\n{text}\nFiles: {', '.join(str(p) for p in self.paths if p.exists())}", flush=True)
        self.show(title, "", text)
        self.button.config(text="Close", command=self.close, state="normal")

    def close(self):
        if self.result is None:
            print("Closed before the test finished.", flush=True)
        self.reader.stopping.set()
        self.reader.join(timeout=1)
        self.saver.stop()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="Compare CSI while still and while moving.")
    parser.add_argument("--port", help="serial port, e.g. COM9 (default: detect)")
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--seconds", type=float, default=30, help="length of each part (default 30)")
    parser.add_argument("--compare", nargs=2, metavar=("STILL", "MOVING"), help="compare saved files")
    args = parser.parse_args()
    if args.compare:
        print(compare(*args.compare))
        return
    if args.seconds < 15:
        sys.exit("--seconds must be at least 15: calibration uses the first 10.")
    root = tk.Tk()
    App(root, args.port or find_port(), args.baud, args.seconds,
        Path("data") / f"motion_{datetime.now():%Y%m%d_%H%M%S}")
    root.mainloop()


if __name__ == "__main__":
    main()
