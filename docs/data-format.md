# Data format

[Back to the README](../README.md)

Recordings are CSV files in `data/`, which git ignores. Each row is one packet. `CSI_DATA` holds
signed integers in pairs, one pair per subcarrier, **imaginary first, then real**:

```python
import csv
import numpy as np

with open("data/your_file.csv") as f:
    rows = list(csv.DictReader(f))

raw = np.array([r["CSI_DATA"].strip("[]").split() for r in rows], dtype=float)
csi = raw[:, 1::2] + 1j * raw[:, 0::2]   # packets x 64 subcarriers
amplitude = np.abs(csi)
t = np.array([float(r["host_time"]) for r in rows])
```

- Subcarrier order is 0..31, then -32..-1. Subcarrier 0 and the band edges are unused.
- Each packet can be measured twice. The board prints the **HT-LTF** (subcarriers -28..28), which has
  finer steps than the **LLTF** (-26..26) and shows slow changes more clearly. `CSI_LTF` in
  `include/config.h` selects it.
- Recordings made before HT-LTF was added hold the LLTF: their `len` is 256 but they have 128 values.
  `read_amplitude` in `tools/csi.py` handles both kinds. Do not mix them when training a model.
- `real_timestamp` is seconds since the board booted. `host_time` is the PC clock.
- `agc_gain` (about 1 dB per step) and `fft_gain` (about 0.25 dB per step) are the receiver gain. The
  board raises them for weak signals, so the amplitude alone does not show how strong the signal is.
  This does, in dB that can be compared between recordings:

  ```python
  gain = np.array([int(r["agc_gain"]) + int(r["fft_gain"]) / 4 for r in rows])
  level = 10 * np.log10((amplitude ** 2).mean(axis=1)) - gain
  ```

- Recordings without these two columns were also scaled automatically: the board doubled the values
  of some packets, so the level jumps by 6 dB. Still / Moving is not affected, because it divides
  each packet by its own mean.
