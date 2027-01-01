<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/sakin-logo-dark.svg">
    <img src="assets/sakin-logo-light.svg" alt="Sakin" width="260">
  </picture>
</p>

# Sakin

Senses whether someone is still or moving from Wi-Fi signals, with an ESP32-S3.
*Sakin* (ساكن) is Arabic for both "still" and "resident".

One ESP32-S3 joins your Wi-Fi, pings the router 100 times a second and records the
channel state information (CSI) of each reply. The CSV columns follow
[ESP32-CSI-Tool](https://github.com/StevenMHernandez/ESP32-CSI-Tool) (Steven M. Hernandez, MIT License).

## 1. Set your Wi-Fi

The first time, make your own settings file:

```powershell
Copy-Item include/config.example.h include/config.h
```

Then edit `WIFI_SSID` and `WIFI_PASSWORD` in `include/config.h`.

The network must be 2.4 GHz with a normal password (WPA2/WPA3 Personal). University-style
logins with a username (WPA2-Enterprise) or a web page are not supported.

## 2. Flash the board

Run these in PowerShell from this folder. Choose by the USB port you plugged into:

| Port on the board | Environment |
|---|---|
| "UART" or "COM" | `s3_uart` |
| "USB" (native) | `s3_usb` |

```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e s3_uart -t upload
```

Flash again after changing anything in `include/config.h`. The first build takes a few minutes. If the upload cannot connect, hold BOOT, tap RESET, release
BOOT, and run it again. Run one build at a time: parallel builds clash inside PlatformIO.

## 3. Record

```powershell
python tools/log_csi.py --seconds 60
```

Without `--seconds` it runs until Ctrl+C. Files go to `data/`. Close any other serial monitor first.

## Live plot

```powershell
python tools/live_plot.py
```

The top chart is the amplitude of each subcarrier now, against its 10-second average. The middle
chart is the last 20 seconds, one row per subcarrier, brighter for stronger. Movement near the
phone or board should show up as the blue line leaving the average and as streaks in the history.

The bottom chart is the **movement speed**. It counts how many times per second the signal goes up and
down: slow movement lights up the bottom rows, fast movement reaches higher, and a quiet room stays
dark.

- One change per second is about 6 cm/s of movement straight towards or away from the phone and board.
  Movement in other directions shows as slower than it is, so read it as a comparison, not a speedometer.
- Changes slower than one per second, such as breathing, are not shown.
- It is half a second behind, and needs at least 80 packets per second.

Above the charts is the Still / Moving label:

- **Calibrating** comes first: keep still for 10 seconds while it measures the quiet score of this
  room. If it sees movement it waits until 10 seconds were quiet.
- **Still / Moving** then compares the movement score of the last half second with a threshold just
  above the highest quiet score. A score only slightly over the threshold also has to change
  smoothly, as a body does, so noise is not taken for movement. It switches back to Still within about 0.7 seconds after movement stops.
- Press **Calibrate** (or C) after moving the phone or the board, or if the label is often wrong.
  To skip calibration and choose the threshold yourself, pass for example `--threshold 4`.
- Move the mouse over a chart to read values. Space pauses the picture.
- Only one program can use the port, so to record while watching add `--save data/walk.csv`.
- To watch a recording: `python tools/live_plot.py --replay data/first_capture.csv`

### Movement log

```powershell
python tools/live_plot.py --log
```

Saves `data/motion_log_<date>.csv` with one row per period:

| Column | Meaning |
|---|---|
| `state` | `Moving`, `Still`, or `No data` (hotspot off, board unplugged, or calibrating again) |
| `start`, `end` | PC time, accurate to about 1 second |
| `duration_s` | Length in seconds |
| `peak_score` | Highest movement score in the period |

Pausing the picture does not pause the log. A row is written when its period ends, so close the
window normally to keep the last one. `--log` and `--save` can be used together.

Movement shorter than 1 second is not logged as `Moving`. It stays part of the `Still` period
around it, so a `Still` row with a peak above the threshold had a brief blip. Change the limit with
`--min-moving 3`, or use `--min-moving 0` to log everything. The label in the window still reacts
at once.

## Motion test

```powershell
python tools/motion_test.py
```

A window guides you through 30 s of keeping still and 30 s of moving, saves both recordings to
`data/`, and compares them. It also prints the threshold that calibration would choose and how often
the Still / Moving label would have been right. The score is how much the shape across subcarriers changes within each
half second, so overall gain changes mostly do not count.

## Reading the data

Each row is one packet. `CSI_DATA` holds signed integers in pairs, one pair per subcarrier,
**imaginary first, then real**:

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
  finer steps than the **LLTF** (-26..26) and shows slow changes more clearly. `CSI_LTF` in `include/config.h` selects it.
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

## If something is wrong

The board prints a status line every 5 seconds, which the logger shows:

| Status | Meaning |
|---|---|
| `network ... not found` | Wrong name, out of range, or a 5 GHz-only network |
| `connecting to ...` for a long time | Usually a wrong password |
| `csi_seen` rises, `from_router` stays 0 | The router is not answering pings |
| `no_ht` rises as fast as `from_router` | The router answers in an older format: set `CSI_LTF` to `CSI_LLTF` |
| `dropped` rises | Serial is too slow: lower `PING_RATE_HZ` |
| Nothing at all | Wrong environment for the USB port (see step 2) |
