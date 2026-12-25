"""Movement score, Still/Moving detector and movement log, shared by the other tools."""

from collections import deque
from datetime import datetime

import numpy as np

# The label returns to Still at most WINDOW_S + HOLD_S after movement stops. Shorter values react
# faster but flicker: on the 2026-12-25 motion test, 0.3 s without a hold broke up real movement.
WINDOW_S = 0.5
HOLD_S = 0.2            # stay on Moving this long after the last high score
BLOCK = 5               # packets averaged together: reduces noise, keeps body movement
MIN_BLOCKS = 4
# The quiet score depends on the room and the signal, so the threshold is measured at the start:
# CALIBRATION_MARGIN times the highest score seen in CALIBRATION_S quiet seconds.
CALIBRATION_S = 10
CALIBRATION_MARGIN = 1.05
# Calibration waits while there is movement: smoother packets than this (see smoothness), or a
# highest score this many times the median one, which means part of the time was not quiet.
QUIET_SMOOTHNESS = 0.3
QUIET_PEAK = 2
# The quiet score can rise a little when things in the room are moved. So a score below this many
# times the threshold only counts as movement if the packets are also smooth.
CLEAR_MOVEMENT = 1.5
MAX_GAP_S = 1           # a longer gap between packets restarts calibration
# Movement shorter than this is left out of the log.
DEFAULT_MIN_MOVING_S = 1.0


def movement_score(amplitude):
    """How much the shape across subcarriers changes within one window, in percent.

    `amplitude` is packets x subcarriers. Each packet is divided by its own mean first, so
    receiver gain changes do not count as movement. Returns None with too few packets.
    """
    blocks = len(amplitude) // BLOCK
    if blocks < MIN_BLOCKS:
        return None
    shape = amplitude / np.maximum(amplitude.mean(axis=1, keepdims=True), 1e-9)
    means = shape[:blocks * BLOCK].reshape(blocks, BLOCK, -1).mean(axis=1)
    return float(100 * means.std(axis=0, ddof=1).mean())


def smoothness(stamps, spread):
    """How alike neighbouring packets are: near 0 for receiver noise, near 1 for body movement.

    `spread` is the standard deviation across subcarriers divided by their mean, one per packet,
    over about WINDOW_S. The straight-line trend is removed first, because a person who keeps still
    also causes slow changes (about 0.3 Hz on the 2026-12-25 test, a typical breathing rate).
    """
    x = stamps - stamps.mean()
    rest = spread - spread.mean()
    rest = rest - x * (x * rest).sum() / max((x ** 2).sum(), 1e-12)
    return float((rest[1:] * rest[:-1]).sum() / max((rest ** 2).sum(), 1e-12))


class Calibration:
    """Looks for CALIBRATION_S quiet seconds and turns their scores into a threshold."""

    def __init__(self):
        self.packets = deque()  # (stamp, spread)
        self.scores = deque()   # (stamp, score)
        self.disturbed = False  # the last CALIBRATION_S held movement

    @property
    def seconds(self):
        return self.packets[-1][0] - self.packets[0][0] if self.packets else 0.0

    def add(self, stamp, spread):
        if self.packets and stamp - self.packets[-1][0] > MAX_GAP_S:
            self.__init__()
        self.packets.append((stamp, spread))

    def update(self, stamp, score):
        """Returns the threshold once there were enough quiet seconds, otherwise None."""
        self.scores.append((stamp, score))
        if self.seconds < CALIBRATION_S:
            return None
        stamps, spread = np.array(self.packets).T
        part = ((stamps - stamps[0]) / WINDOW_S).astype(int)
        parts = [part == i for i in range(part[-1])]
        smooth = [smoothness(stamps[p], spread[p]) for p in parts if p.sum() >= BLOCK * MIN_BLOCKS]
        scores = [score for _, score in self.scores]
        self.disturbed = (not smooth or np.median(smooth) > QUIET_SMOOTHNESS or
                          max(scores) > QUIET_PEAK * np.median(scores))
        if not self.disturbed:
            return CALIBRATION_MARGIN * max(scores)
        # Try again with the oldest second replaced by a new one.
        for old in (self.packets, self.scores):
            while old and old[0][0] < stamps[0] + 1:
                old.popleft()
        return None


class MotionDetector:
    """Feed packets with add(), then call update() as often as a new reading is wanted.

    Without a fixed `threshold` it calibrates first; `moving` is None until that is done.
    """

    def __init__(self, threshold=None):
        self.threshold = threshold
        self.calibration = Calibration() if threshold is None else None
        self.reset()

    def calibrate(self):
        """Measure the threshold again."""
        self.threshold, self.calibration = None, Calibration()
        self.last_high = self.moving = None

    def reset(self):
        self.packets = deque()
        self.last_high = None
        self.score = None
        self.moving = None  # None until there is enough data

    def add(self, stamp, amplitude):
        """`stamp` is the board's clock in seconds."""
        if self.packets and stamp < self.packets[-1][0]:
            self.reset()  # the board restarted
            if self.calibration:
                self.calibration = Calibration()
        spread = amplitude.std() / max(amplitude.mean(), 1e-9)
        self.packets.append((stamp, amplitude, spread))
        if self.calibration:
            self.calibration.add(stamp, spread)
        while self.packets[0][0] <= stamp - WINDOW_S:
            self.packets.popleft()

    def update(self):
        self.score = movement_score(np.array([a for _, a, _ in self.packets])) if self.packets else None
        if self.score is None:
            self.moving = None
            return
        now = self.packets[-1][0]
        if self.calibration:
            self.threshold = self.calibration.update(now, self.score)
            if self.threshold is None:
                return
            self.calibration = None
        if self.score >= self.threshold and (self.score >= CLEAR_MOVEMENT * self.threshold
                                             or self.smoothness() >= QUIET_SMOOTHNESS):
            self.last_high = now
        self.moving = self.last_high is not None and now - self.last_high < HOLD_S

    def smoothness(self):
        return smoothness(np.array([t for t, _, _ in self.packets]),
                          np.array([s for _, _, s in self.packets]))


class Period:
    def __init__(self, state, start):
        self.state, self.start, self.peak = state, start, None
        self.last = start  # latest time this state was seen

    def seen(self, when, score):
        self.last = max(self.last, when)
        if score is not None:
            self.peak = score if self.peak is None else max(self.peak, score)


class MotionLog:
    """Writes one CSV row per period of Moving, Still or No data. Times are Unix seconds.

    Moving periods shorter than `min_moving` seconds are not logged: they become part of the
    Still period around them, whose peak score still shows them.
    """

    def __init__(self, file, min_moving=DEFAULT_MIN_MOVING_S):
        self.file, self.min_moving = file, min_moving
        self.current = None
        self.held = None  # the Still period before a Moving one that may yet prove too short
        file.write("state,start,end,duration_s,peak_score\n")
        file.flush()

    @property
    def state(self):
        return self.current.state if self.current else None

    def set(self, state, when, score=None):
        if self.state == "Moving" and state != "Moving":
            self.drop_if_short()
        if self.state != state:
            if self.state == "Still" and state == "Moving":
                self.held = self.current
            elif self.current:
                self.write(self.current, when)
            self.current = Period(state, when)
        self.current.seen(when, score)
        if self.held and self.current.last - self.current.start >= self.min_moving:
            self.write(self.held, self.current.start)
            self.held = None

    def finish(self, when):
        if self.state == "Moving":
            self.drop_if_short()
        if self.current:
            self.write(self.current, when)
        self.current = None

    def drop_if_short(self):
        """Turn a Moving period that was too short back into Still."""
        moving = self.current
        if moving.last - moving.start >= self.min_moving:
            return
        still = self.held or Period("Still", moving.start)
        still.seen(moving.last, moving.peak)
        self.current, self.held = still, None

    def write(self, period, end):
        times = (datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") for t in (period.start, end))
        peak = "" if period.peak is None else f"{period.peak:.1f}"
        self.file.write(f"{period.state},{','.join(times)},{end - period.start:.1f},{peak}\n")
        self.file.flush()  # keep finished periods even if the program is killed
