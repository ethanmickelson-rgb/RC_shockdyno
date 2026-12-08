# RC shock dyno

Electronics and code for the 1/10 scale shock dyno: a NEMA 17 turns an eccentric disc in a Scotch yoke (6 mm offset, 12 mm stroke), a load cell at the fixed end reads force, and an ESP32 ties force to crank position.

| File | What it is |
|---|---|
| `shock_dyno_esp32/shock_dyno_esp32.ino` | ESP32 firmware (main version). `ADC_TYPE 1` HX711 (today), `ADC_TYPE 2` ADS1220 (upgrade). |
| `dyno_gui.py` | The dyno window: buttons, live force plot, jog, calibrate, test sweeps, results plot. Uses `dyno.py` underneath. |
| `dyno_gui.bat` | Double-click on Windows to open the window. Installs what it needs the first time. |
| `dyno.py` | Laptop script: menu, check, calibrate, run a speed sweep, export tables and plots. Works with either board. |
| `dyno_menu.bat` | Double-click on Windows to open the text menu (same jobs as the window, no plots). |
| `dyno_demo.bat` | Double-click to try the menu on a pretend dyno (no hardware). |
| `docs/wiring.html` | ESP32 wiring diagrams for both setups, built from the part datasheets. |
| `tools/make_wiring_page.py` | Rebuilds `docs/wiring.html` if a pin changes. |
| `cam/CAMGenerator.m` | MATLAB: sine cam DXF for a roller follower. Not used by the Scotch yoke, which needs a plain offset circle. |
| `shock_dyno_v2/shock_dyno_v2.ino`, `docs/wiring_nano.html` | Arduino Nano fallback. Same commands and data format. |

## 1. Hardware today

- Inland ESP32-WROOM-32D dev board, HX711 green board, one 50 kg 3-wire load cell plus two 1 k resistors, TB6600 driver, NEMA 17 (1.5 to 1.7 A), 24 V supply, Scotch yoke: eccentric disc with an 8 mm shaft bore 6 mm off centre, running in a flat-faced slot.
- No index sensor. The script finds full extension by itself at the start of every run.
- Wire it from drawing 1 in `docs/wiring.html`. TB6600 switches: S1 OFF, S2 ON, S3 OFF (1600 pulses per rev), S4 ON, S5 ON, S6 OFF (1.5 A).
- The ESP32 is a 3.3 V board. The HX711 is powered from the `3V3` pin, never from `5V`.
- **ADS1220 instead of the HX711:** wire it from drawing 2, set `ADC_TYPE 2` (keep `USE_INDEX 0` until the hall sensor is fitted). `G` in the Serial Monitor must answer `REG 0E C4 C0 00`.
- **Cam:** `dyno.py` assumes the shaft moves as a pure sine. In a flat-faced yoke slot that is exact only for a plain circle with the bore off centre; the disc diameter does not matter, the offset sets the stroke. Set `crank_radius_mm` in `dyno_config.json` to the offset (6.0). A profile from `CAMGenerator.m` in the slot would bind or rattle by 2.4 mm and read speeds about 10 % off. The disc must be locked to the shaft (D-flat, set screw or clamp): the code takes disc angle = motor angle. Slot clearance shows up as lost motion at the stroke ends.

Firmware settings for this setup are the defaults: `ADC_TYPE 1`, `MICROSTEPS 8`, `USE_INDEX 0`, `USE_BLUETOOTH 0`. Set `HX711_SPS` to 10 if the board's RATE pin has not been changed to 80. (A stock green board runs at 10. The window and the script time the ADC when they connect and warn if the sketch's number is wrong; they use the measured rate either way.)

## 2. Windows setup (once)

1. Install Python 3 from python.org. On the first installer screen tick "Add python.exe to PATH".
2. Open **Command Prompt**: Start menu, type `cmd`, press Enter. Run:
   ```
   py -m pip install pyserial numpy matplotlib pyside6
   ```
   (`dyno_gui.bat` does this for you the first time if you skip it. `pyside6` is only needed for the window.)
3. USB driver for the ESP32 board. It uses a Silicon Labs CP2102 chip, so it needs the **CP210x Universal Windows Driver** from https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers?tab=downloads. Extract the zip, right-click `silabser.inf`, Install (on Windows 11 it may be under "Show more options"). Unplug and replug the board. Device Manager should then list it under **Ports (COM & LPT)** as "Silicon Labs CP210x USB to UART Bridge (COM7)" or similar. The number is different on every computer. (The Nano clone uses a CH340 chip instead: its driver, version 3.7 or older.)
4. Arduino IDE, Boards Manager: install "esp32 by Espressif Systems", version 3.x. The sketch refuses to build on 2.x.
5. Open `shock_dyno_esp32/shock_dyno_esp32.ino`, set the options at the top (section 1), board "ESP32 Dev Module", the port from step 3, Upload. If it hangs at `Connecting...`, hold the BOOT button until it starts writing. If it fails partway, set Tools > Upload Speed to 115200.

## 3. Start the dyno window (or the text menu)

**Close the Arduino Serial Monitor first.** Only one program can use the port at a time.

### The window

Double-click `dyno_gui.bat`. The first time it installs PySide6 and matplotlib (a minute or two), then the window opens and connects to the ESP32 by itself when it is the only USB board plugged in. Otherwise pick the port in the drop-down at the top left and press **Connect**.

| Part of the window | What it does |
|---|---|
| Top bar | Port, Connect, what the board reports, **Check connection**, **Board test**, and the red **STOP**. |
| **STOP** (or the Esc key) | Stops the motor at once and turns the driver off, whatever is running, including a test sweep. |
| Jog the motor | Set a peak shaft speed (box or slider; it shows rev/s and rpm), **Run at this speed**, **Ramp to a stop**, Reverse. While the motor turns the PC watchdog is armed: if the window freezes or crashes, the dyno stops itself within 2 s and the log says so. Closing the window stops the motor too. After a stop the motor ramps down, then the driver switches off so the motor stays cool. Reverse waits for the ramp-down to finish (the firmware refuses a direction change while the crank turns). Zero, Calibrate and Board test are refused while the motor turns. |
| Load cell | Big force readout, **Live view** (force vs time plot, last 10 s), **Zero**, **Calibrate...** (a step-by-step dialog with known masses). Before calibrating it shows raw counts. |
| Test sweep | Name, speeds, a note, then **Run test sweep**. The progress bar counts the speeds; the damping plot fills in when it finishes. It uses the AFCO / Roehrig peak velocity layout: speed from 0 on the x axis, compression force above zero, rebound force below, with each run's compression and rebound slopes (N·s/m) in the legend. Files are saved in `runs` exactly as from the menu. |
| Open a saved run... / Show files | Plot any earlier run folder again, or open the folder with its CSV, MATLAB table and plot. |
| Compare with a saved run... / Clear comparison | Overlay up to 8 runs on the damping plot, one colour and marker each, like a clicker sweep on an AFCO sheet. A new sweep keeps the comparison runs on the plot. |
| Quarter car: damping ratio and Bode... | Opens the quarter-car window (below): MICKSUS's four frequency-response plots for the RC car, using the runs on the damping plot. |
| Log (bottom right) | Everything the dyno and the script report. |

**Yellow note under the top bar:** the load cell ADC is running at a different rate than the sketch says (usually a stock HX711 at 10 samples/s with `HX711_SPS 80`). Everything still works on the measured rate; fix the sketch (or do the RATE pin change) when convenient. At 10 samples/s damping reads low above about 0.02 m/s.

**Dev mode:** with only the ESP32 on USB, a yellow bar says no load cell board is answering. Jog, Check connection and Board test work; the load cell buttons and test sweeps are greyed out (hover for why).

**Practice without hardware:** pick "Simulator" in the port drop-down and press Connect. Everything works on a pretend shock (about 32 N·s/m compression, 46 N·s/m rebound), so a sweep should get close to those numbers. Nothing is sent to the board and the simulator never overwrites your calibration.

If the window will not open, the black window behind it shows why (usually a missing package: run `py -m pip install pyside6 matplotlib`).

### The quarter car window

The experimental side of MICKSUS. Same 2-DOF quarter car as MICKSUS's ride/grip Bode view (`ride_freq.py`), same four plots (body acceleration, tire deflection, body motion, suspension travel), in SI so dyno numbers go straight in. It matches MICKSUS to 3e-9 (`tests/test_quarter_car.py`; run the checks with `py -m unittest`).

- **Inputs:** total mass and front weight %, then per axle the unsprung mass per corner, spring rate at the shock, motion ratio and tire vertical rate. Metric or imperial; values are kept in `quarter_car_inputs.json`.
- **Motion ratio = shock travel / wheel travel.** Move the wheel 10 mm and measure how much the shock shortens. Spring rate and damping at the wheel are the shock values times MR squared, so zeta changes in proportion to MR. Until you measure it, zeta is a guess.
- **Damping:** every run on the damping plot (the last run plus any comparisons) becomes a band between its compression and rebound slopes, in that run's colour. With no run loaded it uses the damping typed in the window.
- **Readout:** body mode and wheel hop (undamped), zeta in compression and rebound (on the sprung mode, as MICKSUS quotes it), the four poles as MATLAB's `damp()` lists them, seal friction as a share of the corner weight, and the road speeds at which evenly spaced bumps drive each mode.
- **Frequency axis 0.5 to 150 Hz.** MICKSUS's Bode stops at 30 Hz, a Baja number; the buggy's measured tire rates put wheel hop near 45 Hz.
- **Write MATLAB script...** saves a self-contained `.m` with these numbers that builds the transfer functions with `tf` and runs `bode`, `pzmap` and `step` (MATLAB Control System Toolbox, or Octave with the control package).
- Total mass (1.6 kg), split (36 % front) and tire rates (6.53 / 6.867 N/mm) are the buggy's numbers. Unsprung mass, spring rate and motion ratio start as placeholders and the readout lists the ones still left.

### The text menu

**Easiest:** double-click `dyno_menu.bat` in this folder.

**Or from Command Prompt:**
```
cd %USERPROFILE%\Documents\GitHub\RC_shockdyno
py dyno.py
```
(Use the folder you cloned the repo into. `cd` only has to be done once per Command Prompt window.)

The script finds the ESP32's port by itself when it is the only USB serial device plugged in. It skips Bluetooth COM ports, and asks if it finds more than one USB board. To force a port, add `--port` with the number Device Manager shows, for example `py dyno.py --port COM7`. A wrong number prints the ports this computer really has.

The menu:

1. Check the connection (board, ADC, speed range, raw reading)
2. Live force readout. Press Z to zero it, Q to go back.
3. Zero the load cell now (do it with nothing attached)
4. Calibrate with known weights
5. Jog the motor: type a peak shaft speed in m/s, 0 to stop, R to reverse, X for an emergency stop
6. Run a test sweep and save the results (asks for a name and the speeds)
7. Board test: the ESP32 sends step pulses and counts them back (nothing needs wiring)

Q quits and turns the motor driver off. Ctrl+C stops the motor from anywhere. Results go in a `runs` folder next to `dyno.py`.
While jogging in the text menu the PC watchdog is not active (it only runs while data streams), so stop the motor before walking away. The window's jog does arm it.

**Only the ESP32 plugged in (dev mode)**

With just the board on USB, the menu opens in dev mode: the header says no load cell board is answering. These work: 1 (check the connection and firmware), 5 (jog: sends step pulses, harmless with nothing wired) and 7 (board test). Options 2, 3, 4 and 6 say they need the load cell board.

Run **7, Board test** first. It runs the step output at 0.25 rev/s for 2 s and checks the ESP32 counted every pulse: this is what tracks crank position (it passed on the first real board, 801 of 801 pulses). Pass = position tracking will work once the motor is wired. Fail = set `PIN_STEP_SENSE` to 32 in the sketch, jumper GPIO25 to GPIO32, upload, test again.
The same check from Command Prompt: `py dyno.py bench`.

To see every menu screen with fake readings (live force, calibrate, a full test sweep), double-click `dyno_demo.bat`. Nothing it does touches the board.

**If it will not connect**

| Message | Fix |
|---|---|
| `COMx does not exist on this computer` | Wrong port number. Use one from the list it prints, or leave `--port` off. |
| `No USB serial port found` | Board unplugged, a charge-only USB cable, or the CP210x driver missing (the board sits under "Other devices" in Device Manager). |
| `COMx is in use by another program` | Close the Arduino Serial Monitor or Serial Plotter. |
| `No answer to '?'` | Firmware not uploaded, or the board was mid-reset. Press EN on the board and try again. |
| `The load cell ADC is not answering` | ADC power or data wiring (drawing 1 or 2), or `ADC_TYPE` does not match the board fitted. Use the menu instead: it opens in dev mode. |

## 4. Bring-up order

Stop at the first step that fails. Step 0 needs only the ESP32 on USB. Steps 1 to 3 and 5 are also in the menu; the commands below do the same thing one at a time, from the same Command Prompt window.

0. **Bare board.** `py dyno.py bench` (menu 7). Link, firmware, step pulses and counter, nothing wired.
1. **Link.** `py dyno.py info` (menu 1). It should say `Board: esp32` and `hx711` and give a raw reading. "ADC not answering" means DT, SCK or 3.3 V power wiring.
2. **Load cell.** `py dyno.py monitor` (menu 2). Press on the cell. The number should move smoothly and come back.
3. **Calibrate.** `py dyno.py calibrate` (menu 4). Zero with nothing attached, then 2 or 3 known weights checked on the kitchen scale. Redo this after moving from the Nano: the bridge voltage is different on 3.3 V.
4. **Motor, no shock.** Arduino Serial Monitor at 500000 baud: `V1` should turn the crank at 1 rev per second, `V0` stops it, `X` cuts the driver. Then `P`: `pos` should have changed and `flags` should read less than 40.
5. **First run, shock fitted, spring off.** `py dyno.py run --name b71_front_test --speeds 0.02,0.05,0.1` (menu 6)
6. Add `--check-slip` to repeat the full-extension check after the run. A changed answer means the motor skipped steps.

Try it with no hardware: `py dyno.py --sim run --name try` (today's setup) or `py dyno.py --sim-ads1220 run --name try` (the upgrade).

If step 4 fails:

- **Motor does not move, or stalls early.** The TB6600 inputs are being driven at 3.3 V, near their minimum current. Add a 74HCT125 buffer (powered from 5 V) between the ESP32 and `PUL+`, `DIR+`.
- **`flags` reads 40 or more, or the script reports a step counter error.** The ESP32 is not seeing its own step pulses. In the firmware set `PIN_STEP_SENSE` to 32 and add a jumper wire from GPIO25 to GPIO32.

## 5. What a run saves

Each run makes a folder in `runs/`.

| File | Use |
|---|---|
| `matlab_table.txt` | `DAMP_V`, `DAMP_COMP`, `DAMP_REB` lines in in/s and lb, ready to paste into `matlab/quarter_car/quarter_car_tabulated.m` (in the Personal-Work repo). |
| `summary.json` | Compression and rebound damping in N·s/m and lb·s/in (MICKSUS takes lb·s/in), static force, seal friction, zero drift, temperatures. |
| Checks in every run | **Skipped steps:** without an index sensor, each speed checks that the force pattern stays put against the step count. If it slides more than 10°, the motor skipped steps: that speed is left out of the fit and the tables, and the sweep stops there. **Lost motion:** the summary reports how far the crank turns after each end of the stroke before the force picks up, in mm. A tight rig reads about 0.3 mm; more is slot clearance or slop. |
| `fv_table.csv` | Force vs speed, SI and inch units. Negative speed is rebound. |
| `loops.csv` | The averaged cycle at every speed. |
| `plot.png` | Damping force at peak speed (AFCO layout: compression up, rebound down) and force vs travel. |
| `raw.npz` | Every sample. `py dyno.py analyze runs/<folder>` redoes the math. |

How the numbers are made:

- Each speed is a steady crank speed. Force is read at the two points of peak shaft speed. Both are at mid stroke, so position forces cancel.
- Damping is the slope of a line through those points. `--fit-max 0.1` fits only the low speed part.
- `py dyno.py predict --piston 4,1.4,400` prints a rough expected curve from hole count, hole size in mm and oil viscosity in cSt. `--expect 4,1.4,400` on `run` draws it on the plot. It is an estimate for a sanity check.

## 6. How the ESP32 version works

- Step pulses come from the LEDC hardware timer. A second hardware block (the pulse counter) counts those pulses, so position does not depend on code timing.
- When the ADC signals a new sample, an interrupt stamps it with the step count and the time. A separate task then reads the bits.
- The data format and commands match the Nano version, so `dyno.py` does not care which board is connected.
- Checked so far: all three builds (HX711, ADS1220 with index sensor, Bluetooth) compile and link against esp32 package 3.3. Nothing has run on hardware.

## 7. Bluetooth (optional, untested)

1. In the firmware set `USE_BLUETOOTH 1` and upload. The build is about 1.1 MB and fits the default 1.3 MB app partition.
2. In Windows Bluetooth settings pair with "ShockDyno". Windows adds two COM ports. Use the outgoing one with `--port`.
3. Everything else is the same, including the menu. Get the dyno working over USB first. iPhones cannot use this kind of Bluetooth (Bluetooth Classic serial); phone control from an iPhone would need a WiFi page served by the ESP32.

## 8. Limits of today's setup

- The HX711 gives 80 samples per second at best, and its filter delays the signal. The script therefore defaults to 0.20 m/s top speed. In simulation at those speeds, rebound damping read about 5 to 8 percent low. At 10 samples/s (stock board) it reads about 25 percent low by 0.06 m/s.
- Sweep speeds are nudged by up to 4 percent when needed so the ADC samples land at different crank angles each revolution (the run's log says when). Results always report the speed actually run.
- The 50 kg cell works at a few percent of its range and is not rated for pulling. Use this setup to prove the chain works. Do not publish numbers from it.
- On 3.3 V the HX711 runs its bridge supply outside the datasheet's regulator margin. Expect a little more noise than on 5 V.
- Without an index sensor nothing detects a skipped step during a run. `--check-slip` catches it afterwards.
- The firmware caps steps at 20,000 per second for the TB6600. With the 6 mm offset and 1600 pulses per rev that is 0.47 m/s.
- The simulator shares the script's crank geometry, so it proves the code, not the mechanics.

## 9. Upgrade path

1. 10 kg tension and compression load cell, ADS1220 board, wired as drawing 2. Set `ADC_TYPE 2`.
2. Hall sensor and magnet on the crank. Set `USE_INDEX 1`. Run `py dyno.py phase` once from Command Prompt (the window has no button for it yet). Without it, runs with the index sensor use a 0 degree offset and split compression and rebound wrongly. Without an index sensor every run finds the offset itself, so this step is not needed today.
3. Default speeds then go to 0.45 m/s, just under the 0.47 m/s firmware cap. 0.5 m/s with the 6 mm offset takes 13.3 rev/s (800 rpm): that needs 4 microsteps (S1 ON, S2 OFF, S3 OFF and `MICROSTEPS 4`) and a motor that holds torque near 800 rpm.

## 10. Serial commands

`?` identify, `G` ADC check, `H` home, `V2.5` speed in rev/s, `V0` stop, `D1`/`D0` forward/reverse, `E0` driver off, `R` raw reading, `C` thermistor, `P` status, `X` emergency stop.
