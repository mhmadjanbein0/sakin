"""Live view of CSI amplitude per subcarrier and movement speed, with a Still/Moving readout.

    python tools/live_plot.py                              # find the board
    python tools/live_plot.py --save data/walk.csv         # plot and record together
    python tools/live_plot.py --log                        # also log when movement starts and stops
    python tools/live_plot.py --replay data/first_capture.csv

Keep still for the first 10 seconds while it measures what quiet looks like. Press C to measure again.
Space pauses the picture (recording continues). Move the mouse over a chart to read values.
"""

import argparse
import ctypes
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path

import numpy as np
import serial

from csi import HT_LTF, SUBCARRIERS, read_amplitude
from log_csi import COLUMNS, find_port, is_valid
from motion import CALIBRATION_S, DEFAULT_MIN_MOVING_S, MotionDetector, MotionLog
from speed import CM_PER_CHANGE, SPEEDS, STEP_S, SpeedHistory

EDGE = 28           # the charts run from -EDGE to +EDGE
BIN_S = 0.05        # width of one history column
HISTORY_S = 20
AVERAGE_S = 10
BINS = round(HISTORY_S / BIN_S)
FRAME_MS = 66
SCALE_STEPS = (10, 20, 30, 40, 60, 80, 100, 150, 200)
SPEED_DB = (6, 30)  # colour range of the speed chart, in dB above the receiver noise

SURFACE, PLANE = "#191919", "#0b0b0b"
INK, INK_2, GRID, AXIS = "#efefef", "#9c9c9c", "#303030", "#474747"
BLUE = "#338ced"
# One hue, dark (near zero) to light (strong).
RAMP = ("#191919", "#0e3d7e", "#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd")


def build_lut():
    stops = np.array([[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in RAMP], float)
    x = np.linspace(0, len(RAMP) - 1, 256)
    return np.stack([np.interp(x, range(len(RAMP)), stops[:, k]) for k in range(3)], 1).astype(np.uint8)


LUT = build_lut()


def parse_row(line):
    """CSV row -> (board time, rssi, amplitude per used subcarrier), or None if too short."""
    fields = line.split(",")
    amplitude = read_amplitude(fields[5], fields[24], fields[25])
    if amplitude is None:
        return None
    return float(fields[23]), int(fields[3]), amplitude


class Reader(threading.Thread):
    """Feeds ("row", arrival time, board time, rssi, amplitude) and ("status", text) into a queue."""

    def __init__(self, out, save=None):
        super().__init__(daemon=True)
        self.out, self.save = out, save
        self.stopping = threading.Event()

    def status(self, text):
        self.out.put(("status", text))

    def handle(self, line):
        if line.startswith("#"):
            # The periodic counters are already on screen as rate and signal.
            if not line.startswith("# csi_seen"):
                self.status(line[1:].strip())
        elif is_valid(line):
            if self.save:
                self.save.write(f"{line},{time.time():.6f}\n")
            row = parse_row(line)
            if row:
                self.out.put(("row", time.monotonic(), *row))


class SerialReader(Reader):
    def __init__(self, out, port, baud, save=None):
        super().__init__(out, save)
        self.port, self.baud = port, baud

    def run(self):
        while not self.stopping.is_set():
            try:
                with serial.serial_for_url(self.port, self.baud, timeout=0.1) as link:
                    self.status(f"Opened {self.port}, waiting for CSI")
                    self.read(link)
            except (serial.SerialException, OSError):
                self.status(f"Cannot read {self.port}. Is it unplugged or open in another program?")
                self.stopping.wait(1)

    def read(self, link):
        pending = b""
        while not self.stopping.is_set():
            pending += link.read(max(1, link.in_waiting))
            *lines, pending = pending.split(b"\n")
            for raw in lines:
                self.handle(raw.decode("ascii", errors="replace").strip())


class ReplayReader(Reader):
    def __init__(self, out, path):
        super().__init__(out)
        self.path = path

    def run(self):
        self.status(f"Replaying {self.path.name}")
        start = first = None
        with self.path.open(encoding="ascii", errors="replace") as f:
            for line in f:
                fields = line.strip().split(",")
                # Drop host_time. Recordings from before the gain columns get zeros there.
                gains = fields[26:28] if len(fields) >= len(COLUMNS) else ["0", "0"]
                line = ",".join(fields[:26] + gains)
                if not is_valid(line):
                    continue
                stamp = float(line.split(",")[23])
                if start is None:
                    start, first = time.monotonic(), stamp
                if self.stopping.wait(max(0, stamp - first - (time.monotonic() - start))):
                    return
                self.handle(line)
        self.status("Replay finished")


class History:
    """Mean amplitude in fixed time bins. A bin with no packets stays NaN, so gaps show as gaps."""

    def __init__(self, width):
        self.sums = np.zeros((BINS, width))
        self.counts = np.zeros(BINS, int)
        self.head = None

    def advance(self, now):
        index = int(now / BIN_S)
        if self.head is None:
            self.head = index
        for i in range(max(self.head + 1, index - BINS + 1), index + 1):
            self.sums[i % BINS] = 0
            self.counts[i % BINS] = 0
        self.head = max(self.head, index)

    def add(self, now, amplitude):
        self.advance(now)
        index = int(now / BIN_S)
        if index > self.head - BINS:
            self.sums[index % BINS] += amplitude
            self.counts[index % BINS] += 1

    def ordered(self):
        """(means oldest to newest, counts)"""
        if self.head is None:
            return np.full_like(self.sums, np.nan), self.counts
        order = np.arange(self.head - BINS + 1, self.head + 1) % BINS
        counts = self.counts[order]
        with np.errstate(invalid="ignore", divide="ignore"):
            return self.sums[order] / counts[:, None], counts


class App:
    def __init__(self, root, reader, rows, recording=None, threshold=None,
                 log=None, log_path=None):
        self.root, self.reader, self.rows, self.recording = root, reader, rows, recording
        self.fixed_threshold = threshold
        self.use(HT_LTF)
        self.log, self.log_path = log, log_path
        self.latest = None
        self.rssi = None
        self.last_row = None
        self.total = 0
        self.paused = False
        self.mouse = None
        self.scale_max = SCALE_STEPS[0]
        self.scale_image = None
        self.message = "Starting"
        self.s = root.winfo_fpixels("1i") / 96

        root.title("CSI live plot")
        root.configure(bg=PLANE)
        # Leave room for the title bar and the taskbar on small screens.
        height = min(self.px(860), root.winfo_screenheight() - self.px(90))
        root.geometry(f"{self.px(1000)}x{height}+{self.px(40)}+0")
        root.minsize(self.px(700), self.px(600))

        bar = tk.Frame(root, bg=PLANE)
        bar.pack(fill="x", padx=self.px(16), pady=(self.px(12), self.px(8)))
        self.info = tk.Label(bar, bg=PLANE, fg=INK, font=("Segoe UI", 11), anchor="w")
        self.info.pack(side="left")
        self.button = tk.Button(bar, text="Pause", width=8, command=self.toggle, bg=GRID, fg=INK,
                                activebackground=AXIS, activeforeground=INK, relief="flat",
                                font=("Segoe UI", 10), takefocus=0)
        self.button.pack(side="right")
        if threshold is None:
            tk.Button(bar, text="Calibrate", width=9, command=self.calibrate, bg=GRID, fg=INK,
                      activebackground=AXIS, activeforeground=INK, relief="flat",
                      font=("Segoe UI", 10), takefocus=0).pack(side="right", padx=(0, self.px(8)))
            root.bind("c", lambda e: self.calibrate())
            root.bind("C", lambda e: self.calibrate())
        self.note = tk.Label(bar, bg=PLANE, fg=INK_2, font=("Segoe UI", 10), anchor="e")
        self.note.pack(side="right", padx=self.px(12))

        row = tk.Frame(root, bg=PLANE)
        row.pack(fill="x", padx=self.px(16), pady=(0, self.px(8)))
        size = self.px(16)
        self.dot = tk.Canvas(row, width=size, height=size, bg=PLANE, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, self.px(8)))
        self.dot_item = self.dot.create_oval(2, 2, size - 2, size - 2, width=self.px(2))
        self.state = tk.Label(row, bg=PLANE, fg=INK, font=("Segoe UI", 18, "bold"), anchor="w", width=10)
        self.state.pack(side="left")
        self.score = tk.Label(row, bg=PLANE, fg=INK_2, font=("Segoe UI", 10), anchor="w")
        self.score.pack(side="left", padx=self.px(8))

        self.canvas = tk.Canvas(root, bg=SURFACE, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=self.px(16), pady=(0, self.px(16)))
        self.canvas.bind("<Motion>", lambda e: setattr(self, "mouse", (e.x, e.y)))
        self.canvas.bind("<Leave>", lambda e: setattr(self, "mouse", None))
        root.bind("<space>", lambda e: self.toggle())
        root.protocol("WM_DELETE_WINDOW", self.close)

        reader.start()
        self.tick()

    def px(self, value):
        return round(value * self.s)

    def toggle(self):
        self.paused = not self.paused
        self.button.config(text="Resume" if self.paused else "Pause")

    def use(self, subcarriers):
        """Start afresh for the measurement the rows hold: HT-LTF, or LLTF in older recordings."""
        self.subcarriers = subcarriers
        self.history = History(len(subcarriers))
        self.speed = SpeedHistory(HISTORY_S)
        self.motion = MotionDetector(self.fixed_threshold)
        self.view = (np.full((BINS, len(subcarriers)), np.nan), None, None,
                     self.speed.ordered(time.monotonic()))
        self.latest = None

    def calibrate(self):
        if self.log and self.log.state and self.last_row is not None:
            self.log.set("No data", self.wall(self.last_row))
        self.motion.calibrate()

    def close(self):
        self.reader.stopping.set()
        self.reader.join(timeout=1)
        self.root.destroy()

    # ---- data ----

    def tick(self):
        self.drain()
        if not self.paused:
            self.update_view()
        self.update_text()
        self.draw()
        self.root.after(FRAME_MS, self.tick)

    def drain(self):
        fresh = []
        while True:
            try:
                item = self.rows.get_nowait()
            except queue.Empty:
                break
            if item[0] == "status":
                self.message = item[1]
                continue
            _, when, stamp, self.rssi, amplitude = item
            if len(amplitude) != len(self.subcarriers):
                self.use(SUBCARRIERS[len(amplitude)])
                fresh = []
            self.motion.add(stamp, amplitude)
            self.history.add(when, amplitude)
            self.speed.add(when, stamp, amplitude)
            self.last_row = when
            self.total += 1
            fresh.append(amplitude)
            # Every few packets rather than once per frame, so nothing is missed if drawing stalls.
            if self.total % 5 == 0:
                self.motion.update()
                self.log_motion(when, stamp)
        if fresh:
            self.latest = np.mean(fresh, axis=0)
        elif self.log and self.log.state and not self.is_live():
            self.log.set("No data", self.wall(self.last_row))
        self.history.advance(time.monotonic())

    @staticmethod
    def wall(when):
        """Monotonic time -> Unix time."""
        return time.time() - (time.monotonic() - when)

    def log_motion(self, when, stamp):
        if not self.log or self.motion.moving is None:
            return
        now, motion = self.wall(when), self.motion
        # The label waits before returning to Still; the log uses the last high score instead.
        if motion.moving or self.log.state == "Moving":
            now -= stamp - motion.last_high
        self.log.set("Moving" if motion.moving else "Still", now, motion.score)

    def finish_log(self):
        if self.log and self.last_row is not None:
            self.log.finish(self.wall(self.last_row if self.is_live() else time.monotonic()))

    def update_view(self):
        means, counts = self.history.ordered()
        recent = means[-round(AVERAGE_S / BIN_S):]
        recent = recent[~np.isnan(recent[:, 0])]
        average = recent.mean(0) if len(recent) else None
        latest = self.latest if self.is_live() else None
        self.view = (means, latest, average, self.speed.ordered(time.monotonic()))
        if counts.any():
            peak = np.nanmax(means)
            self.scale_max = next((s for s in SCALE_STEPS if s >= peak), SCALE_STEPS[-1])

    def is_live(self):
        return self.last_row is not None and time.monotonic() - self.last_row < 1

    def update_text(self):
        # Last full second, leaving out the bin still being filled.
        rate = self.history.ordered()[1][-21:-1].sum()
        if self.is_live():
            text = f"{rate} packets/s     Signal {self.rssi} dBm     {self.total:,} received"
        else:
            text = "No CSI arriving"
        self.info.config(text=text)
        self.update_motion()
        note = self.message if not self.is_live() else ""
        parts = ["Paused" if self.paused else "",
                 f"Recording to {self.recording.name}" if self.recording else "",
                 f"Logging to {self.log_path.name}" if self.log else "", note]
        self.note.config(text="  |  ".join(p for p in parts if p))

    def update_motion(self):
        motion = self.motion
        if not self.is_live():
            state, fill, outline, detail = "No data", PLANE, AXIS, ""
        elif motion.calibration:
            state, fill, outline = "Calibrating", PLANE, AXIS
            left = max(1, round(CALIBRATION_S - motion.calibration.seconds))
            detail = (f"Movement seen. Keep still for {CALIBRATION_S} s" if motion.calibration.disturbed
                      else f"Keep still, {left} s left")
        elif motion.moving is None:
            state, fill, outline, detail = "No data", PLANE, AXIS, ""
        else:
            # Filled or hollow as well as coloured, so it does not rely on colour.
            state, fill, outline = ("Moving", BLUE, BLUE) if motion.moving else ("Still", PLANE, INK_2)
            detail = f"Movement score {motion.score:.1f}%  (Moving from {motion.threshold:.1f}%)"
        self.dot.itemconfig(self.dot_item, fill=fill, outline=outline)
        self.state.config(text=state)
        self.score.config(text=detail)

    # ---- drawing ----

    def text(self, x, y, value, color=INK_2, size=9, anchor="center", bold=False):
        font = ("Segoe UI", size, "bold") if bold else ("Segoe UI", size)
        return self.canvas.create_text(x, y, text=value, fill=color, font=font, anchor=anchor)

    def draw(self):
        c, px = self.canvas, self.px
        c.delete("all")
        width, height = c.winfo_width(), c.winfo_height()
        if width < px(300) or height < px(300):
            return
        left, right = px(56), width - px(20)
        top, gap = px(44), px(84)
        plot_height = (height - top - 2 * gap - px(44)) // 3
        for chart in (self.draw_line_chart, self.draw_history, self.draw_speed):
            chart(left, top, right, top + plot_height)
            top += plot_height + gap

    def draw_line_chart(self, x0, y0, x1, y1):
        c, px = self.canvas, self.px
        _, latest, average, _ = self.view

        def x_of(k):
            return x0 + (k + EDGE + 1) / (2 * EDGE + 2) * (x1 - x0)

        def y_of(a):
            return y1 - min(a, self.scale_max) / self.scale_max * (y1 - y0)

        self.text(x0, y0 - px(26), "Amplitude per subcarrier", INK, 11, "w", bold=True)
        # Legend, right-aligned.
        ly = y0 - px(26)
        self.text(x1, ly, f"{AVERAGE_S} s average", INK_2, 9, "e")
        c.create_line(x1 - px(110), ly, x1 - px(82), ly, fill=INK_2, width=px(1.5), dash=(6, 4))
        self.text(x1 - px(128), ly, "Now", INK_2, 9, "e")
        c.create_line(x1 - px(184), ly, x1 - px(160), ly, fill=BLUE, width=px(2))

        intervals = {10: 2, 30: 3, 60: 3, 150: 3}.get(self.scale_max, 4)  # whole-number ticks
        for i in range(intervals + 1):
            value = self.scale_max * i / intervals
            y = y_of(value)
            c.create_line(x0, y, x1, y, fill=AXIS if i == 0 else GRID)
            self.text(x0 - px(8), y, f"{value:g}", anchor="e")
        for k in (-EDGE, -20, -10, 0, 10, 20, EDGE):
            self.text(x_of(k), y1 + px(12), f"{k:+d}" if k else "0")
        self.text((x0 + x1) / 2, y1 + px(30), "Subcarrier")

        for values, style in ((average, dict(fill=INK_2, width=px(1.5), dash=(6, 4))),
                              (latest, dict(fill=BLUE, width=px(2), joinstyle="round", capstyle="round"))):
            if values is None:
                continue
            for half in (self.subcarriers < 0, self.subcarriers > 0):  # subcarrier 0 carries nothing
                points = [p for k, a in zip(self.subcarriers[half], values[half])
                          for p in (x_of(k), y_of(a))]
                c.create_line(*points, **style)

        if average is None and latest is None:
            self.text((x0 + x1) / 2, (y0 + y1) / 2, "Waiting for CSI", INK_2, 11)
            return
        if self.mouse and x0 <= self.mouse[0] <= x1 and y0 <= self.mouse[1] <= y1:
            i = int(np.argmin([abs(x_of(k) - self.mouse[0]) for k in self.subcarriers]))
            x = x_of(self.subcarriers[i])
            c.create_line(x, y0, x, y1, fill=AXIS)
            lines = [f"Subcarrier {self.subcarriers[i]:+d}"]
            if latest is not None:
                y, r = y_of(latest[i]), px(4)
                c.create_oval(x - r, y - r, x + r, y + r, fill=BLUE, outline=SURFACE, width=px(2))
                lines.append(f"Now {latest[i]:.1f}")
            if average is not None:
                lines.append(f"Average {average[i]:.1f}")
            self.tooltip(lines)

    def draw_history(self, x0, y0, x1, y1):
        px = self.px
        means = self.view[0]
        width, height = x1 - x0, y1 - y0

        self.text(x0, y0 - px(20), f"Last {HISTORY_S} seconds", INK, 11, "w", bold=True)
        self.draw_colour_scale(x1, y0, "Amplitude  0", f"{self.scale_max}")

        # Rows run from +EDGE at the top to -EDGE at the bottom, with an empty row for subcarrier 0.
        count = 2 * EDGE + 1
        grid = np.full((count, BINS), np.nan)
        grid[EDGE - self.subcarriers] = means.T
        self.image = self.draw_grid(grid / self.scale_max, x0, y0, x1, y1)

        for k in (EDGE, EDGE // 2, 0, -EDGE // 2, -EDGE):
            self.text(x0 - px(8), y0 + (EDGE - k + 0.5) / count * height, f"{k:+d}" if k else "0", anchor="e")
        self.draw_time_axis(x0, x1, y1, "Time (each row is one subcarrier)")

        if self.mouse and x0 <= self.mouse[0] < x1 and y0 <= self.mouse[1] < y1:
            row = int((self.mouse[1] - y0) * count // height)
            col = int((self.mouse[0] - x0) * BINS // width)
            value = grid[row, col]
            k = EDGE - row
            shown = "Not used" if k not in self.subcarriers else "No packets" if np.isnan(value) else f"Amplitude {value:.1f}"
            self.tooltip([f"Subcarrier {k:+d}" if k else "Subcarrier 0", shown,
                          f"{(BINS - 1 - col) * BIN_S:.1f} s ago"])

    def draw_speed(self, x0, y0, x1, y1):
        """How many times per second the signal goes up and down: higher means faster movement."""
        px = self.px
        grid = self.view[3][::-1]  # fastest at the top
        count, columns = grid.shape
        low, high = SPEED_DB

        self.text(x0, y0 - px(20), "Movement speed (bottom slow, top fast)", INK, 11, "w", bold=True)
        self.draw_colour_scale(x1, y0, "Weak", "Strong")
        self.speed_image = self.draw_grid((grid - low) / (high - low), x0, y0, x1, y1)
        for speed in (1, 5, 10, 15, 20):
            self.text(x0 - px(8), y0 + (SPEEDS[-1] - speed + 0.5) / count * (y1 - y0), f"{speed}/s", anchor="e")
        self.draw_time_axis(x0, x1, y1, "Time (each row is a number of changes per second)")

        if self.mouse and x0 <= self.mouse[0] < x1 and y0 <= self.mouse[1] < y1:
            row = int((self.mouse[1] - y0) * count // (y1 - y0))
            col = int((self.mouse[0] - x0) * columns // (x1 - x0))
            speed, value = SPEEDS[-1] - row, grid[row, col]
            shown = ("Not measured" if np.isnan(value) else "Only noise" if value < low
                     else f"{value:.0f} dB above noise")
            self.tooltip([f"{speed} changes/s, about {speed * CM_PER_CHANGE:.0f} cm/s", shown,
                          f"{(columns - 1 - col) * STEP_S:.1f} s ago"])

    def draw_colour_scale(self, x1, y0, low, high):
        c, px = self.canvas, self.px
        bar_w, bar_h = px(120), px(8)
        bx, by = x1 - px(44) - bar_w, y0 - px(24)
        if not self.scale_image:
            ramp = np.broadcast_to(LUT[np.linspace(0, 255, bar_w).astype(int)], (bar_h, bar_w, 3))
            self.scale_image = self.photo(ramp)
        c.create_image(bx, by, image=self.scale_image, anchor="nw")
        self.text(bx - px(6), by + bar_h / 2, low, anchor="e")
        self.text(bx + bar_w + px(6), by + bar_h / 2, high, anchor="w")

    def draw_grid(self, values, x0, y0, x1, y1):
        """Rows x columns of 0 to 1 as a picture. The caller must keep the result, or it disappears."""
        width, height = x1 - x0, y1 - y0
        level = (np.nan_to_num(np.clip(values, 0, 1)) * 255).astype(int)
        rows = np.arange(height) * level.shape[0] // height
        cols = np.arange(width) * level.shape[1] // width
        image = self.photo(LUT[level[np.ix_(rows, cols)]])
        self.canvas.create_image(x0, y0, image=image, anchor="nw")
        self.canvas.create_line(x0, y1, x1, y1, fill=AXIS)
        return image

    def draw_time_axis(self, x0, x1, y1, title):
        for ago in range(HISTORY_S, -1, -5):
            self.text(x1 - ago / HISTORY_S * (x1 - x0), y1 + self.px(12), f"{ago} s ago" if ago else "now",
                      anchor="center" if ago else "e")
        self.text((x0 + x1) / 2, y1 + self.px(30), title)

    @staticmethod
    def photo(rgb):
        h, w, _ = rgb.shape
        return tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + rgb.astype(np.uint8).tobytes())

    def tooltip(self, lines):
        c, px = self.canvas, self.px
        x, y = self.mouse[0] + px(14), self.mouse[1] + px(14)
        item = c.create_text(x + px(8), y + px(6), text="\n".join(lines), fill=INK,
                             font=("Segoe UI", 9), anchor="nw")
        bx0, by0, bx1, by1 = c.bbox(item)
        dx = min(0, c.winfo_width() - px(12) - bx1)
        dy = min(0, c.winfo_height() - px(10) - by1)
        c.move(item, dx, dy)
        box = c.create_rectangle(bx0 + dx - px(8), by0 + dy - px(6), bx1 + dx + px(8), by1 + dy + px(6),
                                 fill=PLANE, outline=AXIS)
        c.tag_raise(item, box)


def main():
    parser = argparse.ArgumentParser(description="Live view of CSI amplitude per subcarrier.")
    parser.add_argument("--port", help="serial port, e.g. COM9 (default: detect)")
    parser.add_argument("--baud", type=int, default=921600)
    parser.add_argument("--save", type=Path, help="also record every row to this new CSV file")
    parser.add_argument("--log", type=Path, nargs="?", const=Path(), metavar="FILE",
                        help="log movement periods to a new CSV (default: data/motion_log_<date>.csv)")
    parser.add_argument("--min-moving", type=float, default=DEFAULT_MIN_MOVING_S, metavar="SECONDS",
                        help="with --log, ignore movement shorter than this "
                             f"(default {DEFAULT_MIN_MOVING_S}, 0 logs everything)")
    parser.add_argument("--replay", type=Path, help="play a saved CSV instead of using the board")
    parser.add_argument("--threshold", type=float, metavar="PERCENT",
                        help="movement score that counts as Moving (default: measured at the start)")
    args = parser.parse_args()

    if args.threshold is not None and args.threshold <= 0:
        sys.exit("--threshold must be above 0.")
    if args.min_moving < 0:
        sys.exit("--min-moving cannot be negative.")
    if args.log == Path():
        args.log = Path("data") / f"motion_log_{datetime.now():%Y%m%d_%H%M%S}.csv"
    if args.replay and (args.save or args.log):
        sys.exit("--save and --log work with the board, not with --replay.")
    if args.replay and not args.replay.is_file():
        sys.exit(f"{args.replay} not found.")
    if args.save and args.save.exists():
        sys.exit(f"{args.save} already exists; choose another --save.")
    if args.log and args.log.exists():
        sys.exit(f"{args.log} already exists; choose another --log.")

    rows = queue.Queue()
    save = None
    if args.replay:
        reader = ReplayReader(rows, args.replay)
    else:
        port = args.port or find_port()
        if args.save:
            args.save.parent.mkdir(parents=True, exist_ok=True)
            save = args.save.open("x", encoding="ascii", newline="\n")
            save.write(",".join(COLUMNS) + ",host_time\n")
        reader = SerialReader(rows, port, args.baud, save)

    log = None
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        log = MotionLog(args.log.open("x", encoding="ascii", newline="\n"), args.min_moving)

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled Windows displays
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    app = App(root, reader, rows, args.save, args.threshold, log, args.log)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        reader.stopping.set()
        reader.join(timeout=1)
    if save:
        save.close()
        print(f"Saved to {args.save}")
    if log:
        app.finish_log()
        log.file.close()
        print(f"Movement log saved to {args.log}")


if __name__ == "__main__":
    main()
