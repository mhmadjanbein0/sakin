"""How fast the signal changes over time, which shows slow and fast movement apart."""

from collections import deque

import numpy as np

# When a path from the router to the board gets one wavelength longer or shorter, the amplitude goes
# up and down once. A body moving straight at them changes its path by twice the distance it moves,
# so one change per second is about half a wavelength (6 cm) per second.
CM_PER_CHANGE = 100 * 3e8 / 2.44e9 / 2

WINDOW_S = 1.0       # each column looks at this much signal, so changes slower than 1/s are not shown
STEP_S = 0.1         # width of one column
SAMPLE_HZ = 100      # packets are put on this even time grid first
SPEEDS = np.arange(1, 21)  # changes per second, one row each
# Body movement hardly reaches these, so they show the receiver noise of the moment.
NOISE_HZ = (30, 45)
MIN_PACKETS = 80     # with fewer in one window, the noise above cannot be measured
MAX_GAP_S = 0.1


def change_speeds(stamps, amplitude):
    """Strength of the changes at each of SPEEDS, in dB above the receiver noise.

    `stamps` are board times in seconds and `amplitude` is packets x subcarriers, over WINDOW_S.
    Returns None if there are too few packets or a gap between them.
    """
    if len(stamps) < MIN_PACKETS or np.diff(stamps).max() > MAX_GAP_S:
        return None
    # As in movement_score: without the mean of each packet, receiver gain does not count.
    shape = amplitude / np.maximum(amplitude.mean(axis=1, keepdims=True), 1e-9)
    count = round(WINDOW_S * SAMPLE_HZ)
    grid = stamps[-1] - np.arange(count)[::-1] / SAMPLE_HZ
    even = np.stack([np.interp(grid, stamps, column) for column in shape.T], axis=1)
    even -= even.mean(axis=0)
    power = (np.abs(np.fft.rfft(even * np.hanning(count)[:, None], axis=0)) ** 2).mean(axis=1)
    hz = np.fft.rfftfreq(count, 1 / SAMPLE_HZ)
    noise = np.median(power[(hz >= NOISE_HZ[0]) & (hz <= NOISE_HZ[1])])
    return 10 * np.log10(np.maximum(np.interp(SPEEDS, hz, power), 1e-12) / max(noise, 1e-12))


class SpeedHistory:
    """The last `seconds` of change_speeds, one column per STEP_S."""

    def __init__(self, seconds):
        self.count = round(seconds / STEP_S)
        self.packets = deque()  # (board time, amplitude)
        self.columns = deque()  # (column number, values)
        self.last = None

    def add(self, when, stamp, amplitude):
        """`when` is the PC time the packet arrived, `stamp` is the board's clock."""
        if self.packets and stamp < self.packets[-1][0]:
            self.packets.clear()  # the board restarted
        self.packets.append((stamp, amplitude))
        while self.packets[0][0] <= stamp - WINDOW_S:
            self.packets.popleft()
        # The result belongs to the middle of the window.
        number = int((when - WINDOW_S / 2) / STEP_S)
        if self.last is not None and number <= self.last:
            return
        values = change_speeds(np.array([t for t, _ in self.packets]),
                               np.array([a for _, a in self.packets]))
        if values is not None:
            # Packets can arrive in bursts, so fill one skipped column.
            first = number - 1 if self.last == number - 2 else number
            self.columns.extend((n, values) for n in range(first, number + 1))
        self.last = number
        while self.columns and self.columns[0][0] <= number - self.count:
            self.columns.popleft()

    def ordered(self, now):
        """SPEEDS x columns, oldest to newest. Columns without enough packets are NaN."""
        grid = np.full((len(SPEEDS), self.count), np.nan)
        newest = int(now / STEP_S)
        for number, values in self.columns:
            i = self.count - 1 - (newest - number)
            if 0 <= i < self.count:
                grid[:, i] = values
        return grid
