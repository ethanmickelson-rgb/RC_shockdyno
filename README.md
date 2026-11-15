# RC shock dyno

Electronics and code for the 1/10 scale shock dyno: a NEMA 17 turns a 5 mm cam, a load cell at the fixed end reads force, and an ESP32 ties force to crank position.

| File | What it is |
|---|---|
| `shock_dyno_esp32/shock_dyno_esp32.ino` | ESP32 firmware (main version). `ADC_TYPE 1` HX711 (today), `ADC_TYPE 2` ADS1220 (upgrade). |
| `dyno.py` | Laptop script: check, calibrate, run a speed sweep, export tables and plots. Works with either board. |
| `docs/wiring.html` | ESP32 wiring diagrams for both setups, built from the part datasheets. |
| `tools/make_wiring_page.py` | Rebuilds `docs/wiring.html` if a pin changes. |
| `shock_dyno_v2/shock_dyno_v2.ino`, `docs/wiring_nano.html` | Arduino Nano fallback. Same commands and data format. |

## 1. Hardware today

- Inland ESP32-WROOM-32D dev board, HX711 green board, one 50 kg 3-wire load cell plus two 1 k resistors, TB6600 driver, NEMA 17 (1.5 to 1.7 A), 24 V supply, 5 mm cam.
- No index sensor. The script finds full extension by itself at the start of every run.
- Wire it from drawing 1 in `docs/wiring.html`. TB6600 switches: S1 OFF, S2 ON, S3 OFF (1600 pulses per rev), S4 ON, S5 ON, S6 OFF (1.5 A).
- The ESP32 is a 3.3 V board. The HX711 is powered from the `3V3` pin, never from `5V`.

Firmware settings for this setup are the defaults: `ADC_TYPE 1`, `MICROSTEPS 8`, `USE_INDEX 0`, `USE_BLUETOOTH 0`. Set `HX711_SPS` to 10 if the board's RATE pin has not been changed to 80.

## 2. Windows setup

1. Install Python 3 from python.org and tick "Add to PATH".
2. In a terminal: `py -m pip install pyserial numpy matplotlib`
3. Arduino IDE: Boards Manager, install "esp32 by Espressif Systems", version 3.x. The sketch refuses to build on 2.x.
4. Open `shock_dyno_esp32/shock_dyno_esp32.ino`. Board "DOIT ESP32 DEVKIT V1". Upload. If it hangs at "Connecting...", hold the BOOT button until it starts.
5. Find the port in Device Manager under Ports, for example COM5. The board needs the CP210x or CH340 USB driver.

## 3. Bring-up order

Stop at the first step that fails.

1. **Link.** `py dyno.py --port COM5 info`. It should say `Board: esp32` and `hx711` and give a raw reading. "ADC not answering" means DT, SCK or 3.3 V power wiring.
2. **Load cell.** `py dyno.py --port COM5 monitor`. Press on the cell. The number should move smoothly and come back.
3. **Calibrate.** `py dyno.py --port COM5 calibrate`. Zero with nothing attached, then 2 or 3 known weights checked on the kitchen scale. Redo this after moving from the Nano: the bridge voltage is different on 3.3 V.
4. **Motor, no shock.** Arduino Serial Monitor at 500000 baud: `V1` should turn the crank at 1 rev per second, `V0` stops it, `X` cuts the driver. Then `P`: `pos` should have changed and `flags` should read less than 40.
5. **First run, shock fitted, spring off.** `py dyno.py --port COM5 run --name b71_front_test --speeds 0.02,0.05,0.1`
6. Add `--check-slip` to repeat the full-extension check after the run. A changed answer means the motor skipped steps.

Try it with no hardware: `py dyno.py --sim run --name try` (today's setup) or `py dyno.py --sim-ads1220 run --name try` (the upgrade).

If step 4 fails:

- **Motor does not move, or stalls early.** The TB6600 inputs are being driven at 3.3 V, near their minimum current. Add a 74HCT125 buffer (powered from 5 V) between the ESP32 and `PUL+`, `DIR+`.
- **`flags` reads 40 or more, or the script reports a step counter error.** The ESP32 is not seeing its own step pulses. In the firmware set `PIN_STEP_SENSE` to 32 and add a jumper wire from GPIO25 to GPIO32.

## 4. What a run saves

Each run makes a folder in `runs/`.

| File | Use |
|---|---|
| `matlab_table.txt` | `DAMP_V`, `DAMP_COMP`, `DAMP_REB` lines in in/s and lb, ready to paste into `matlab/quarter_car/quarter_car_tabulated.m`. |
| `summary.json` | Compression and rebound damping in N·s/m and lb·s/in (MICKSUS takes lb·s/in), static force, seal friction, zero drift, temperatures. |
| `fv_table.csv` | Force vs speed, SI and inch units. Negative speed is rebound. |
| `loops.csv` | The averaged cycle at every speed. |
| `plot.png` | Force vs speed and force vs travel. |
| `raw.npz` | Every sample. `py dyno.py analyze runs/<folder>` redoes the math. |

How the numbers are made:

- Each speed is a steady crank speed. Force is read at the two points of peak shaft speed. Both are at mid stroke, so position forces cancel.
- Damping is the slope of a line through those points. `--fit-max 0.1` fits only the low speed part.
- `py dyno.py predict --piston 4,1.4,400` prints a rough expected curve from hole count, hole size in mm and oil viscosity in cSt. `--expect 4,1.4,400` on `run` draws it on the plot. It is an estimate for a sanity check.

## 5. How the ESP32 version works

- Step pulses come from the LEDC hardware timer. A second hardware block (the pulse counter) counts those pulses, so position does not depend on code timing.
- When the ADC signals a new sample, an interrupt stamps it with the step count and the time. A separate task then reads the bits.
- The data format and commands match the Nano version, so `dyno.py` does not care which board is connected.
- Checked so far: all three builds (HX711, ADS1220 with index sensor, Bluetooth) compile and link against esp32 package 3.3. Nothing has run on hardware.

## 6. Bluetooth (optional, untested)

1. In the firmware set `USE_BLUETOOTH 1` and upload. The build is about 1.1 MB and fits the default 1.3 MB app partition.
2. In Windows Bluetooth settings pair with "ShockDyno". Windows adds two COM ports. Use the outgoing one with `--port`.
3. Everything else is the same. Get the dyno working over USB first.

## 7. Limits of today's setup

- The HX711 gives 80 samples per second at best, and its filter delays the signal. The script therefore defaults to 0.20 m/s top speed. In simulation at those speeds, rebound damping read about 8 percent low.
- The 50 kg cell works at a few percent of its range and is not rated for pulling. Use this setup to prove the chain works. Do not publish numbers from it.
- On 3.3 V the HX711 runs its bridge supply outside the datasheet's regulator margin. Expect a little more noise than on 5 V.
- Without an index sensor nothing detects a skipped step during a run. `--check-slip` catches it afterwards.
- The firmware caps steps at 20,000 per second for the TB6600. With the 5 mm cam and 1600 pulses per rev that is 0.39 m/s.
- The simulator shares the script's crank geometry, so it proves the code, not the mechanics.

## 8. Upgrade path

1. 10 kg tension and compression load cell, ADS1220 board, wired as drawing 2. Set `ADC_TYPE 2`.
2. Hall sensor and magnet on the crank. Set `USE_INDEX 1`. Run `py dyno.py phase` once.
3. Default speeds then go to 0.50 m/s. Reaching it with a 5 mm cam needs 4 microsteps (S1 ON, S2 OFF, S3 OFF and `MICROSTEPS 4`) and a motor that holds torque near 950 rpm.

## 9. Serial commands

`?` identify, `G` ADC check, `H` home, `V2.5` speed in rev/s, `V0` stop, `D1`/`D0` forward/reverse, `E0` driver off, `R` raw reading, `C` thermistor, `P` status, `X` emergency stop.
