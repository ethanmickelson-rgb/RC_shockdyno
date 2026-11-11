# RC shock dyno

Electronics and code for the 1/10 scale shock dyno: a NEMA 17 turns a 5 mm cam, a load cell at the fixed end reads force, and an Arduino Nano ties force to crank position.

| File | What it is |
|---|---|
| `shock_dyno_v2/shock_dyno_v2.ino` | Nano firmware. One file, two ADC choices: `ADC_TYPE 1` HX711 (today), `ADC_TYPE 2` ADS1220 (upgrade). |
| `dyno.py` | Laptop script: check, calibrate, run a speed sweep, export tables and plots. |
| `docs/wiring.html` | Wiring diagrams for both setups, built from the part datasheets. |
| `tools/make_wiring_page.py` | Rebuilds `docs/wiring.html` if a pin changes. |

## 1. Hardware today

- Arduino Nano, HX711 green board, one 50 kg 3-wire load cell plus two 1 k resistors, TB6600 driver, NEMA 17 (1.5 to 1.7 A), 24 V supply, 5 mm cam.
- No index sensor. The script finds full extension by itself at the start of every run.
- Wire it from drawing 1 in `docs/wiring.html`. TB6600 switches: S1 OFF, S2 ON, S3 OFF (1600 pulses per rev), S4 ON, S5 ON, S6 OFF (1.5 A).

Firmware settings for this setup are the defaults: `ADC_TYPE 1`, `MICROSTEPS 8`, `USE_INDEX 0`. Set `HX711_SPS` to 10 if the board's RATE pin has not been changed to 80.

## 2. Windows setup

1. Install Python 3 from python.org and tick "Add to PATH".
2. In a terminal: `py -m pip install pyserial numpy matplotlib`
3. Arduino IDE: open `shock_dyno_v2/shock_dyno_v2.ino`, board "Arduino Nano", processor "ATmega328P" (try "Old Bootloader" if upload fails), upload.
4. Find the port in Device Manager under Ports, for example COM5. A clone Nano may need the CH340 driver.

## 3. Bring-up order

Stop at the first step that fails.

1. **Link.** `py dyno.py --port COM5 info`. It should report `hx711` and a raw reading. "ADC not answering" means DT or SCK wiring.
2. **Load cell.** `py dyno.py --port COM5 monitor`. Press on the cell. The number should move smoothly and come back.
3. **Calibrate.** `py dyno.py --port COM5 calibrate`. Zero with nothing attached, then 2 or 3 known weights checked on the kitchen scale.
4. **Motor, no shock.** Arduino Serial Monitor at 500000 baud: `V1` should turn the crank at 1 rev per second, `V0` stops it, `X` cuts the driver.
5. **First run, shock fitted, spring off.** `py dyno.py --port COM5 run --name b71_front_test --speeds 0.02,0.05,0.1`
6. Add `--check-slip` to repeat the full-extension check after the run. A changed answer means the motor skipped steps.

Try it with no hardware: `py dyno.py --sim run --name try` (today's setup) or `py dyno.py --sim-ads1220 run --name try` (the upgrade).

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

## 5. Limits of today's setup

- The HX711 gives 80 samples per second at best, and its filter delays the signal. The script therefore defaults to 0.20 m/s top speed. In simulation at those speeds, rebound damping read about 8 percent low.
- The 50 kg cell works at a few percent of its range and is not rated for pulling. Use this setup to prove the chain works. Do not publish numbers from it.
- Without an index sensor nothing detects a skipped step during a run. `--check-slip` catches it afterwards.
- The firmware caps steps at 20,000 per second for the TB6600. With the 5 mm cam and 1600 pulses per rev that is 0.39 m/s.
- The simulator shares the script's crank geometry, so it proves the code, not the mechanics.

## 6. Upgrade path

1. 10 kg tension and compression load cell, ADS1220 board, wired as drawing 2. Set `ADC_TYPE 2`.
2. Hall sensor and magnet on the crank. Set `USE_INDEX 1`. Run `py dyno.py phase` once.
3. Default speeds then go to 0.50 m/s. Reaching it with a 5 mm cam needs 4 microsteps (S1 ON, S2 OFF, S3 OFF and `MICROSTEPS 4`) and a motor that holds torque near 950 rpm.

## 7. Serial commands

`?` identify, `G` ADC check, `H` home, `V2.5` speed in rev/s, `V0` stop, `D1`/`D0` forward/reverse, `E0` driver off, `R` raw reading, `C` thermistor, `P` status, `X` emergency stop.
