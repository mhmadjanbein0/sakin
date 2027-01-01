# Guide

[Back to the README](../README.md)

## Live plot

```powershell
python tools/live_plot.py
```

The top chart is the amplitude of each subcarrier now, against its 10-second average. The middle
chart is the last 20 seconds, one row per subcarrier, brighter for stronger. Movement near the
router or board shows up as the blue line leaving the average and as streaks in the history.

The bottom chart is the **movement speed**. It counts how many times per second the signal goes up and
down: slow movement lights up the bottom rows, fast movement reaches higher, and a quiet room stays
dark.

- One change per second is about 6 cm/s of movement straight towards or away from the router and board.
  Movement in other directions shows as slower than it is, so read it as a comparison, not a speedometer.
- Changes slower than one per second, such as breathing, are not shown.
- It is half a second behind, and needs at least 80 packets per second.

Above the charts is the Still / Moving label:

- **Calibrating** comes first: keep still for 10 seconds while it measures the quiet score of this
  room. If it sees movement it waits until 10 seconds were quiet.
- **Still / Moving** then compares the movement score of the last half second with a threshold just
  above the highest quiet score. A score only slightly over the threshold also has to change
  smoothly, as a body does, so noise is not taken for movement. It switches back to
  Still within about 0.7 seconds after movement stops.
- Press **Calibrate** (or C) after moving the router or the board, or if the label is often wrong.
  To skip calibration and choose the threshold yourself, pass for example `--threshold 4`.
- Move the mouse over a chart to read values. Space pauses the picture.
- Only one program can use the port, so to record while watching add `--save data/walk.csv`.
- To watch a recording: `python tools/live_plot.py --replay data/walk.csv`

## Movement log

```powershell
python tools/live_plot.py --log
```

Saves `data/motion_log_<date>.csv` with one row per period:

| Column | Meaning |
|---|---|
| `state` | `Moving`, `Still`, or `No data` (Wi-Fi off, board unplugged, or calibrating again) |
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
the Still / Moving label would have been right.

The score is how much the shape across subcarriers changes within each half second, so changes in
overall gain mostly do not count.

## Recording raw data

```powershell
python tools/log_csi.py --seconds 60
```

Without `--seconds` it runs until Ctrl+C. Files go to `data/`. Close any other serial monitor first.

## Troubleshooting

**The upload cannot connect:** hold BOOT, tap RESET, release BOOT, and run it again. Run one build at
a time: parallel builds clash inside PlatformIO.

**The settings seem ignored:** flash again after changing anything in `include/config.h`.

**No data arrives:** the board prints a status line every 5 seconds. `python tools/log_csi.py` shows it:

| Status | Meaning |
|---|---|
| `network ... not found` | Wrong name, out of range, or a 5 GHz-only network |
| `connecting to ...` for a long time | Usually a wrong password |
| `csi_seen` rises, `from_router` stays 0 | The router is not answering pings |
| `no_ht` rises as fast as `from_router` | The router answers in an older format: set `CSI_LTF` to `CSI_LLTF` |
| `dropped` rises | Serial is too slow: lower `PING_RATE_HZ` |
| Nothing at all | Wrong environment for the USB port (see [Get started](../README.md#get-started), step 3) |
