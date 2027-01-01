<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/sakin-logo-dark.svg">
    <img src="assets/sakin-logo-light.svg" alt="Sakin" width="200">
  </picture>
</p>

<p align="center">
  <b>Detects movement in a room from Wi-Fi signals, with one ESP32-S3 and no camera.</b><br>
  <i>Sakin</i> (ساكن) is Arabic for both "still" and "resident".
</p>

![The live plot while someone moves: signal per subcarrier, the last 20 seconds, and movement speed](docs/live-plot.png)

When someone moves, the Wi-Fi signal between your router and the board changes shape. Sakin measures
that change 100 times a second, shows it live, and tells you **Still** or **Moving**. It is a small,
readable project for learning how Wi-Fi sensing works.

- **Live view** of the signal, its last 20 seconds, and how fast the movement is
- **Calibrates itself** to your room in about 10 seconds, with no AI model to train
- **Records** raw data to CSV, and logs when movement started and stopped

## How it works

```mermaid
flowchart TB
    R[Wi-Fi router] -- "ping replies,<br>100 per second" --> B["ESP32-S3<br>measures each reply"]
    B -- "USB" --> P["Python on your PC<br>scores the change"]
    P --> S["Still or Moving"]
    P --> C["Live charts"]
```

1. The board pings the router. Each reply crosses the room and bounces off walls, furniture and people.
2. For every reply, the board measures the signal on 56 narrow frequencies, called subcarriers. This is
   the **channel state information** (CSI).
3. The PC scores how much the shape across those subcarriers changed in the last half second. In a
   quiet room the score stays low. A moving body pushes it above the level measured at calibration.

## What you need

- An **ESP32-S3** board and a USB **data** cable
- A **2.4 GHz** Wi-Fi network with a normal password. A phone hotspot works too. Networks that ask for
  a username or open a login page do not.
- A PC with [Python 3](https://www.python.org/downloads/) and
  [PlatformIO](https://docs.platformio.org/en/latest/core/installation/index.html).
  Sakin was made and tested on Windows only.

## Get started

**1. Download the project**

```powershell
git clone https://github.com/mhmadjanbein0/sakin.git
cd sakin
pip install numpy pyserial
```

**2. Add your Wi-Fi.** Make your own settings file, then set `WIFI_SSID` and `WIFI_PASSWORD` in it.
Git ignores this file, so your password stays on your PC.

```powershell
Copy-Item include/config.example.h include/config.h
notepad include/config.h
```

**3. Flash the board.** Use `s3_uart` if the cable is in the port marked "UART" or "COM", or `s3_usb`
for the port marked "USB". The first build takes a few minutes.

```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e s3_uart -t upload
```

**4. Watch it live.** Keep still for the first 10 seconds while it calibrates, then move around.

```powershell
python tools/live_plot.py
```

Something not working? See [Troubleshooting](docs/guide.md#troubleshooting).

## Tools

| Command | What it does |
|---|---|
| `python tools/live_plot.py` | Live charts and the Still / Moving label |
| `python tools/live_plot.py --log` | The same, and saves when movement started and stopped |
| `python tools/live_plot.py --replay FILE` | Plays a recording again, without the board |
| `python tools/log_csi.py --seconds 60` | Records raw CSI to a CSV file |
| `python tools/motion_test.py` | Guided test: 30 s still, 30 s moving, then compares them |

More detail:

- **[Guide](docs/guide.md)**: reading the charts, calibration, the movement log, troubleshooting
- **[Data format](docs/data-format.md)**: what is in the CSV files, and how to load them in Python

## What it can and cannot do

Sakin detects **movement**, and that is all it claims:

- It cannot tell who is moving, where they are, or how many people there are.
- **Still does not mean empty.** Someone sitting quietly looks the same as an empty room.
- It does not measure breathing or heart rate.
- It has only been tried in a few short recordings with one board. Expect to calibrate again when you
  move the board or the router.

## Project layout

| Path | Contents |
|---|---|
| `src/main.cpp` | Board firmware: joins Wi-Fi, pings the router, prints the CSI |
| `include/config.example.h` | Settings to copy and edit |
| `tools/motion.py` | Movement score, calibration, and the Still / Moving decision |
| `tools/speed.py` | Movement speed chart calculation |
| `tools/live_plot.py` | The live window |

## Credits

The CSV columns follow [ESP32-CSI-Tool](https://github.com/StevenMHernandez/ESP32-CSI-Tool) by
Steven M. Hernandez (MIT License).

## License

[MIT](LICENSE). You can use and change Sakin freely, as long as you keep the copyright notice.
